#!/bin/bash
# Acceptance: set up the bundled Git platform, deploy from it, back up and restore.
# Against Forgejo itself: DEPLOYZ_FORGEJO_IMAGE=codeberg.org/forgejo/forgejo:15 bash tests/acceptance_forgejo.sh
export WAIT=300
export DEPLOYZ_FORGEJO_IMAGE=${DEPLOYZ_FORGEJO_IMAGE:-gitea/gitea:1.22}
EXTRA="-f tests/forgejo.override.yaml"
source "$(dirname "$0")/lib.sh"
OUT=$(dc exec -T core deployz setup --forgejo)
expect "account for the human printed" "$(echo "$OUT" | grep -c 'Anmelden als deployz-admin')" 1
PASSWORD=$(echo "$OUT" | grep -A1 'Anmelden als' | tail -1)
expect "password works but must be changed" "$(docker exec deployz-forgejo curl -s -u "deployz-admin:$PASSWORD" localhost:3000/api/v1/user | grep -c 'must change your password')" 1
expect "second call changes nothing" "$(dc exec -T core deployz forgejo | grep -c Anmelden || true)" 0
TOKENS=$(echo "select count(*) from access_token t join user u on u.id=t.uid where u.name='deployz-admin';" \
  | docker exec -i -u git deployz-forgejo sqlite3 /data/gitea/gitea.db)
expect "one-time token of the human deleted" "$TOKENS" 0
code() { curl -sS --noproxy '*' -o /dev/null -w '%{http_code}' -H 'Host: git.apps.test' "$@"; }
expect "reachable through the proxy" "$(code localhost:18080/user/login)" 200
expect "nothing visible without signing in" "$(code localhost:18080/api/v1/repos/search)" 403
# An app container shares a network with Traefik but must not reach the Git platform.
TIP=$(docker inspect deployz-traefik --format '{{range .NetworkSettings.Networks}}{{.IPAddress}} {{end}}' | cut -d' ' -f1)
NET=$(docker inspect deployz-traefik --format '{{range $k, $v := .NetworkSettings.Networks}}{{$k}} {{end}}' | cut -d' ' -f1)
dc exec -T core deployz setup --lan 10.0.0.0/8 >/dev/null
sleep 2
expect "container has no access" "$(docker run --rm --network $NET curlimages/curl:8.11.1 -s -o /dev/null -w '%{http_code}' -H 'Host: git.apps.test' http://$TIP/)" 403
# Create the repository and push the demo app, all inside the Docker network.
ADMIN() { dc exec -T core python - "$@" <<'PY'
import sys
from deployz.cli import _service
forge = next(f for f in _service().forges() if f.kind == "forgejo")
forge.call("POST", "/orgs/apps/repos", {"name": "demo", "private": True})
PY
}
ADMIN
dc exec -T core python - <<'PY'
import subprocess
from deployz.cli import _service
git = _service().git()
git._run("push", "--quiet", "http://git.apps.test/apps/demo.git", "main", "v1.0.0", cwd="/tmp/demo")
PY
expect "app registered" "$(api -o /dev/null -w '%{http_code}' $BASE/apps -d '{"name":"demo","repo_url":"http://git.apps.test/apps/demo.git"}')" 201
J=$(release v1.0.0 job_id); expect "release from Forgejo on DEV" "$(wait_job $J)" succeeded
expect "backup by command" "$(dc exec -T core deployz forgejo --backup | grep -c '^Backup angelegt')" 1
expect "backup folder closed to other users" "$(stat -c %a "$DEPLOYZ_BACKUP_DIR")" 700
# as written by 0.9.0 and older; must move to the folder on the next start
dc exec -T core sh -c 'mkdir -p /var/lib/deployz/backups/_forgejo && echo old > /var/lib/deployz/backups/_forgejo/20200101T000000Z.tar.gz'
expect "keeps running after the backup" "$(docker inspect -f '{{.State.Status}}' deployz-forgejo)" running
# Recreate core and Traefik: the Git network and the test agent's internal route must work again afterwards.
dc down >/dev/null 2>&1; expect "Forgejo keeps running without deployz" "$(docker inspect -f '{{.State.Status}}' deployz-forgejo)" running
dc up -d >/dev/null 2>&1
inner() { dc exec -T core python -c "
import urllib.request as u
print(u.build_opener(u.ProxyHandler({})).open(u.Request('http://deployz-traefik:8081/', headers={'Host': 'demo-dev.internal'}), timeout=5).status)" 2>/dev/null || true; }
for _ in $(seq 50); do [ "$(inner)" = 200 ] && break; sleep 2; done
expect "internal route after recreation" "$(inner)" 200
expect "old backup moved to the folder" "$(docker run --rm -v "$DEPLOYZ_BACKUP_DIR:/b:ro" alpine:3.21 cat /b/_forgejo/20200101T000000Z.tar.gz)" old
# Total loss: container and volume gone, back from the archive.
docker rm -f deployz-forgejo >/dev/null; docker volume rm dz-accept-git_forgejo >/dev/null
ARCHIVE=$(dc exec -T core sh -c 'ls /backups/_forgejo | grep tar.gz | tail -1')
expect "restore" "$(dc exec -T core deployz forgejo --restore "$ARCHIVE" | grep -c '^Wiederhergestellt')" 1
for _ in $(seq 40); do [ "$(dc exec -T core python -c "
from deployz.cli import _service
s = _service(); print(len(s.git().tags('http://git.apps.test/apps/demo.git')))" 2>/dev/null)" = 1 ] && break; sleep 1; done
expect "repository and token after the restore" "$(dc exec -T core python -c "
from deployz.cli import _service
print(_service().git().tags('http://git.apps.test/apps/demo.git'))")" "['v1.0.0']"
expect "second restore backs up first" "$(dc exec -T core deployz forgejo --restore "$ARCHIVE" | grep -c 'Vorheriger Stand: vorher-')" 1
docker stats --no-stream --format 'RAM {{.MemUsage}}' deployz-forgejo
