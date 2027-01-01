#!/bin/bash
# Acceptance: the app's checks run in a real container; if they fail, DEV stays unchanged.
export WAIT=300
source "$(dirname "$0")/lib.sh"
checks() { repo "sed -i '/^checks:/d' deployz.yaml && echo 'checks: {run: \"$1\"}' >> deployz.yaml && git commit -qam checks && git tag $2"; }
dev() { docker ps --format '{{.Names}} {{.Image}}' | grep "^dz-$APP-dev-"; }
api $BASE/apps -d "{\"name\":\"$APP\",\"repo_url\":\"file:///tmp/demo\"}" >/dev/null
checks 'test -f app.py && echo CHECK-OK' v1.1.0
J=$(release v1.1.0 job_id); expect "passed checks: on DEV" "$(wait_job $J)" succeeded
expect "output in the job log" "$(api $BASE/jobs/$J | grep -c CHECK-OK)" 1
BEFORE=$(dev)
checks 'echo CHECK-BROKEN; exit 1' v1.2.0
J=$(release v1.2.0 job_id); expect "failed checks: job red" "$(wait_job $J)" failed
expect "DEV unchanged" "$(dev)" "$BEFORE"
expect "no check container left" "$(docker ps -aq --filter name=dz-check- | wc -l)" 0
