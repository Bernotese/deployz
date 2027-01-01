#!/bin/bash
# Acceptance: generated secrets reach real containers, differ per environment and stay stable.
export WAIT=300
source "$(dirname "$0")/lib.sh"
repo 'printf "secrets:\n  APP_ADMIN_USER: {value: admin}\n  APP_ADMIN_PASSWORD:\n" >> deployz.yaml && git commit -qam secrets && git tag v1.1.0'
api $BASE/apps -d '{"name":"demo","repo_url":"file:///tmp/demo"}' >/dev/null
env_of() { docker exec "$(docker ps --format '{{.Names}}' | grep "^dz-demo-$1-")" printenv APP_ADMIN_PASSWORD; }
deploy() {
  R=$(release $1 id); J=$(release $1 job_id); expect "$1 on DEV" "$(wait_job $J)" succeeded
  J=$(api -X POST "$BASE/releases/$R/promote?force=true" | jq_ '["job_id"]'); expect "$1 to PROD" "$(wait_job $J)" succeeded
}
deploy v1.1.0
DEV=$(env_of dev); PROD=$(env_of prod)
expect "values differ" "$([ "$DEV" != "$PROD" ] && [ ${#DEV} = 32 ] && echo yes)" yes
expect "DEV readable with a token" "$(api $BASE/apps/demo/dev/secrets | jq_ '["APP_ADMIN_PASSWORD"]')" "$DEV"
expect "PROD blocked for tokens" "$(api -o /dev/null -w '%{http_code}' $BASE/apps/demo/prod/secrets)" 403
repo 'git commit -qm two --allow-empty && git tag v1.2.0'
deploy v1.2.0
expect "DEV stays after an update" "$(env_of dev)" "$DEV"
expect "PROD stays after an update" "$(env_of prod)" "$PROD"
