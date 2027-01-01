#!/bin/bash
# Shared harness: deployz + Traefik as containers (own project, own ports), demo repository inside core.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
export DEPLOYZ_GIT_PROJECT=dz-accept-git   # never the real project: cleanup deletes the volume
export DEPLOYZ_BACKUP_DIR=$(mktemp -d)   # never the real backups
export DEPLOYZ_PORT=18000 DEPLOYZ_HTTP_PORT=18080 DEPLOYZ_HTTPS_PORT=18443
dc() { docker compose -p dz-accept -f compose.yaml -f tests/acceptance.override.yaml ${EXTRA:-} "$@"; }
api() { curl -sS --noproxy '*' -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' "$@"; }
jq_() { python3 -c "import sys,json;print(json.load(sys.stdin)$1)"; }
web() { curl -sS --noproxy '*' -m 5 -H "Host: $1" "localhost:18080${2:-/}"; }
BASE=localhost:18000/api/v1
APP=${APP:-demo}
LOAD=
cleanup() {
  [ -n "$LOAD" ] && kill "$LOAD" 2>/dev/null || true
  # Deletion is refused while a job runs: retry, otherwise app containers would stay behind.
  if [ -n "${TOKEN:-}" ]; then
    for _ in $(seq 60); do
      code=$(api -o /dev/null -w '%{http_code}' -X DELETE "$BASE/apps/$APP?confirm=$APP" || true)
      [ "$code" != 409 ] && break; sleep 2
    done
  fi
  dc exec -T core sh -c 'rm -rf /backups/*' >/dev/null 2>&1 || true   # owned by root
  dc down --volumes >/dev/null 2>&1 || true
  docker compose -p $DEPLOYZ_GIT_PROJECT down >/dev/null 2>&1 || true
  docker volume rm ${DEPLOYZ_GIT_PROJECT}_forgejo >/dev/null 2>&1 || true
}
trap cleanup EXIT
wait_job() {
  for _ in $(seq ${WAIT:-180}); do
    STATUS=$(api $BASE/jobs/$1 | jq_ '["status"]')
    [[ $STATUS == succeeded || $STATUS == failed ]] && { echo "$STATUS"; return; }; sleep 1
  done; echo timeout
}
expect() { if [ "$2" = "$3" ]; then echo "ok   $1"; else echo "FAIL $1: '$2' instead of '$3'"; api $BASE/jobs/${J:-1} || true; docker ps -a --format "{{.Names}} {{.Status}}"; exit 1; fi; }
repo() { dc exec -T core sh -c "cd /tmp/demo && $1"; }
release() { api $BASE/releases -d "{\"app\":\"$APP\",\"ref\":\"$1\"}" | jq_ '["'$2'"]'; }

dc up -d --build --quiet-pull >/dev/null 2>&1
TOKEN=$(dc exec -T core deployz setup --domain apps.test --tls off --lan 127.0.0.0/8,172.16.0.0/12 | tail -1)
dc cp examples/demo-app core:/tmp/demo >/dev/null 2>&1
dc exec -T -u root -e APP="$APP" core sh -c 'cd /tmp/demo && chown -R root . && sed -i "s/^strategy: recreate.*/strategy: blue-green/; s/^name: demo/name: $APP/" deployz.yaml
  git config --global user.name t && git config --global user.email t@t
  git init -q -b main && git add -A && git commit -qm "first version" && git tag v1.0.0'
