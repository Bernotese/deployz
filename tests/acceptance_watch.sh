#!/bin/bash
# Acceptance: a deliberate PROD error becomes exactly one finding, an outage right after a release is
# rolled back. Real containers, real Traefik access log, no AI.
export WAIT=300
source "$(dirname "$0")/lib.sh"
api $BASE/apps -d '{"name":"demo","repo_url":"file:///tmp/demo"}' >/dev/null
deploy() {
  R=$(release $1 id); J=$(release $1 job_id); expect "$1 on DEV" "$(wait_job $J)" succeeded
  J=$(api -X POST "$BASE/releases/$R/promote?force=true" | jq_ '["job_id"]'); expect "$1 to PROD" "$(wait_job $J)" succeeded
}
findings() { api $BASE/findings | jq_ '.__len__()'; }
api -X PUT $BASE/apps/demo/prod/secrets -d '{"name":"DEMO_BUGS","value":"crash"}' >/dev/null
deploy v1.0.0
sleep 75
expect "quiet operation, no findings" "$(findings)" 0
for _ in 1 2; do curl -sS --noproxy '*' -H 'Host: demo.apps.test' localhost:18080/add -d "title=$(printf 'a%.0s' $(seq 60))" >/dev/null; sleep 70; done
expect "exactly one finding" "$(findings)" 1
expect "second occurrence counted" "$(api $BASE/findings | jq_ '[0]["count"]')" 2

repo 'git commit -qm "second" --allow-empty && git tag v2.0.0'
api -X PUT $BASE/apps/demo/prod/secrets -d '{"name":"DEMO_BUGS","value":""}' >/dev/null
deploy v2.0.0
docker stop dz-demo-prod-green >/dev/null
for _ in $(seq 100); do [ "$(web demo.apps.test /health 2>/dev/null)" = v1.0.0 ] && break; sleep 3; done
expect "automatically back to v1" "$(web demo.apps.test /health)" "v1.0.0"
api $BASE/findings | python3 -c 'import sys,json;[print("     Finding:",f["severity"],f["status"],f["count"],f["title"]) for f in json.load(sys.stdin)]'
