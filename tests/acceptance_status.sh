#!/bin/bash
# Acceptance of the status API with real containers. Writes the sample responses to $OUT.
export WAIT=300
source "$(dirname "$0")/lib.sh"
OUT=${OUT:-/tmp/dz-status}; mkdir -p "$OUT"
sed_yaml='s/^name: \(.*\)/name: \1\ndescription: Small todo list\nicon: todoist/'
repo "sed -i '$sed_yaml' deployz.yaml && git commit -qam 'Description and icon' && git tag v1.1.0"
api $BASE/apps -d '{"name":"demo","repo_url":"file:///tmp/demo"}' >/dev/null
R=$(release v1.1.0 id); J=$(release v1.1.0 job_id); expect "DEV" "$(wait_job $J)" succeeded
J=$(api -X POST "$BASE/releases/$R/promote?force=true" | jq_ '["job_id"]'); expect "PROD" "$(wait_job $J)" succeeded
READ=$(api $BASE/tokens -d '{"name":"dashboard","role":"status"}' | jq_ '["token"]')
status() { curl -sS --noproxy '*' -H "Authorization: Bearer $READ" "$BASE/status/$1"; }
sleep 70   # one monitoring pass
status system > "$OUT/system.json"; status apps > "$OUT/apps.json"
expect "token must not read logs" "$(curl -sS --noproxy '*' -o /dev/null -w '%{http_code}' -H "Authorization: Bearer $READ" $BASE/apps/demo/prod/logs)" 403
STATE=$(python3 -c 'import json,sys;a={e["group"]:e for e in json.load(open(sys.argv[1]))["apps"]};print(a["prod"]["status"],a["prod"]["health"]["status"])' "$OUT/apps.json")
expect "PROD is running according to the API" "$STATE" "running healthy"
T=$(curl -sS --noproxy '*' -o /dev/null -w '%{time_total}' -H "Authorization: Bearer $READ" $BASE/status/apps)
expect "response in under 2 s ($T s)" "$(python3 -c "print($T<2)")" True
dc restart core >/dev/null 2>&1
for _ in $(seq 30); do curl -sf --noproxy '*' localhost:18000/health >/dev/null && break; sleep 1; done
expect "instance_id survives a restart" "$(status system | jq_ '["instance_id"]')" "$(jq_ '["instance_id"]' < "$OUT/system.json")"
expect "app IDs survive a restart" "$(status apps | jq_ '["apps"][0]["id"]')" "$(jq_ '["apps"][0]["id"]' < "$OUT/apps.json")"
