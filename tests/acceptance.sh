#!/bin/bash
# Acceptance: releases, blue/green, failed update, rollback. Apps are checked through the proxy.
source "$(dirname "$0")/lib.sh"
expect "starts empty" "$(api $BASE/apps)" "[]"
api $BASE/apps -d '{"name":"demo","repo_url":"file:///tmp/demo"}' >/dev/null

R1=$(release v1.0.0 id); J=$(release v1.0.0 job_id)
expect "v1 on DEV" "$(wait_job $J)" succeeded
expect "DEV through the proxy" "$(web demo-dev.apps.test /health)" "v1.0.0"
expect "v1 to PROD" "$(wait_job $(api -X POST $BASE/releases/$R1/promote?force=true | jq_ '["job_id"]'))" succeeded
expect "PROD through the proxy" "$(web demo.apps.test /health)" "v1.0.0"
web demo.apps.test /add >/dev/null || true
curl -sS --noproxy '*' -H 'Host: demo.apps.test' localhost:18080/add -d 'title=keep-me' >/dev/null

( while :; do web demo.apps.test /health 2>/dev/null; echo; sleep 0.1; done ) > /tmp/dz-load.txt & LOAD=$!

repo 'git commit -qm "second version" --allow-empty && git tag v2.0.0'
R2=$(release v2.0.0 id); J=$(release v2.0.0 job_id)
expect "v2 on DEV" "$(wait_job $J)" succeeded
api -X PUT $BASE/apps/demo/prod/secrets -d '{"name":"DEMO_BUGS","value":"unhealthy"}' >/dev/null
expect "broken v2 fails" "$(wait_job $(api -X POST $BASE/releases/$R2/promote?force=true | jq_ '["job_id"]'))" failed
expect "PROD stays on v1" "$(web demo.apps.test /health)" "v1.0.0"

api -X PUT $BASE/apps/demo/prod/secrets -d '{"name":"DEMO_BUGS","value":""}' >/dev/null
repo 'git commit -qm "third version" --allow-empty && git tag v3.0.0'
R3=$(release v3.0.0 id); J=$(release v3.0.0 job_id)
expect "v3 on DEV" "$(wait_job $J)" succeeded
expect "v3 to PROD" "$(wait_job $(api -X POST $BASE/releases/$R3/promote?force=true | jq_ '["job_id"]'))" succeeded
expect "PROD is v3" "$(web demo.apps.test /health)" "v3.0.0"
expect "data survives the update" "$(web demo.apps.test / | grep -c keep-me)" 1
expect "backup before every update attempt" "$(dc exec -T core sh -c 'ls /var/lib/deployz/backups/demo/prod/*/web0.tar.gz | wc -l' | tr -d ' ')" 2
expect "Rollback" "$(wait_job $(api -X POST $BASE/apps/demo/prod/rollback | jq_ '["job_id"]'))" succeeded
expect "PROD is v1 again" "$(web demo.apps.test /health)" "v1.0.0"
kill $LOAD; LOAD=
echo "Requests during the releases: $(grep -c . /tmp/dz-load.txt), without a version: $(grep . /tmp/dz-load.txt | grep -vc '^v[0-9]' || true)"
