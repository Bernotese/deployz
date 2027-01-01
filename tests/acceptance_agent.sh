#!/bin/bash
# Acceptance: an agent with a deploy-dev token goes all the way using real Git and the REST API.
export WAIT=300
export DEPLOYZ_FORGEJO_IMAGE=${DEPLOYZ_FORGEJO_IMAGE:-gitea/gitea:1.22}
EXTRA="-f tests/forgejo.override.yaml"
source "$(dirname "$0")/lib.sh"
W=$(mktemp -d); ROOT=$PWD; trap 'cd "$ROOT"; sed 's/dz_[A-Za-z0-9_-]*/TOKEN/g' "$W/git.log" > /tmp/aa-git.log; docker logs deployz-forgejo > /tmp/aa-forge.log 2>&1; cleanup; rm -rf "$W"' EXIT
dc exec -T core deployz forgejo >/dev/null
expect "repository created" "$(dc exec -T core deployz repo demo | grep -c '^Angelegt')" 1
expect "second call adopts it" "$(dc exec -T core deployz repo demo | grep -c '^Übernommen')" 1
AGENT=$(api $BASE/tokens -d '{"name":"agent","role":"deploy-dev","app":"demo"}' | jq_ '["token"]')
READER=$(api $BASE/tokens -d '{"name":"reader","role":"read"}' | jq_ '["token"]')
OTHER=$(api $BASE/tokens -d '{"name":"stranger","role":"deploy-dev","app":"other"}' | jq_ '["token"]')
as() { local t=$1; shift; curl -sS --noproxy '*' -H "Authorization: Bearer $t" -H 'Content-Type: application/json' "$@"; }
url() { echo "http://x:$1@localhost:18000/git/demo.git"; }
g() { GIT_TERMINAL_PROMPT=0 no_proxy='*' NO_PROXY='*' git -c user.name=a -c user.email=a@a "$@" >>"$W/git.log" 2>&1 && echo yes || echo no; }
expect "no access without a token" "$(g ls-remote http://localhost:18000/git/demo.git)" no
expect "no access with another app's token" "$(g ls-remote "$(url $OTHER)")" no
expect "reader may clone" "$(g clone "$(url $READER)" "$W/reader")" yes
expect "agent clones" "$(g clone "$(url $AGENT)" "$W/demo")" yes
cp -r examples/demo-app/. "$W/demo/"; cd "$W/demo"
git checkout -qb feature; git add -A; g commit -qm "Demo-App" >/dev/null
head -c 3000000 /dev/urandom > large.bin; git add -A; g commit -qm "large file" >/dev/null   # pushed in several chunks
expect "reader must not push" "$(g push "$(url $READER)" feature)" no
expect "main is protected" "$(g push origin feature:main)" no
expect "agent pushes a branch" "$(g push origin feature)" yes
N=$(as $AGENT $BASE/apps/demo/pulls -d '{"branch":"feature","title":"First version"}' | jq_ '["number"]')
SHA=$(git rev-parse HEAD)
merge() { as $AGENT -o /dev/null -w '%{http_code}' $BASE/apps/demo/pulls/$N/merge -d "{\"sha\":\"$1\"}"; }
expect "no merge without a result" "$(merge $SHA)" 409
check() { as $AGENT $BASE/apps/demo/pulls/$N | jq_ '["check"]' | grep -o "success\|failure" || true; }
for _ in $(seq 100); do C=$(check); [ -n "$C" ] && break; sleep 2; done
expect "pull request on DEV, status green" "$C" success
expect "no merge with a wrong sha" "$(merge 0000000000000000000000000000000000000000)" 409
expect "agent merges" "$(merge $SHA)" 200
g fetch origin >/dev/null; git checkout -q main; g merge --ff-only origin/main >/dev/null
git tag v1.0.0; expect "agent tags" "$(g push origin v1.0.0)" yes
cd - >/dev/null
for _ in $(seq 50); do R=$(api $BASE/apps/demo/releases | jq_ '[0]'); [[ $R == *v1.0.0* ]] && break; sleep 2; done
expect "tag is detected automatically" "$(echo "$R" | grep -c v1.0.0)" 1
R=$(release v1.0.0 id); J=$(release v1.0.0 job_id); expect "tag on DEV" "$(wait_job $J)" succeeded
expect "tag is a PROD candidate" "$(api $BASE/releases/$R | jq_ '["dev_only"]')" None
expect "agent must not promote to PROD" "$(as $AGENT -X POST -o /dev/null -w '%{http_code}' "$BASE/releases/$R/promote?force=true")" 403
expect "no platform token in any output" "$(api $BASE/events | grep -c oauth2 || true)" 0
