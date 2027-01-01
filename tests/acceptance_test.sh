#!/bin/bash
# Acceptance: a real agent blocks a defective version and lets the fix go to PROD automatically.
# Needs a Claude login on this machine; costs two to three test runs.
export EXTRA="-f tests/acceptance.hostrunner.yaml" WAIT=900
cd "$(dirname "$0")/.."
RUNNER_PORT=8090 BROWSER_PROXY=http://core:3128 \
  PLAYWRIGHT_CMD='["docker","run","-i","--rm","--init","--network","dz-accept_default","mcr.microsoft.com/playwright/mcp"]' \
  python3 deployz/runner.py > /tmp/dz-runner.log 2>&1 & RUNNER=$!
source tests/lib.sh
trap 'kill $RUNNER 2>/dev/null; cleanup' EXIT
expect "runner signed in" "$(api $BASE/runner | jq_ '["logged_in"]')" True
api $BASE/apps -d "{\"name\":\"$APP\",\"repo_url\":\"file:///tmp/demo\"}" >/dev/null
api -X PATCH $BASE/apps/$APP -d '{"promotion":"auto"}' >/dev/null
api -X PUT $BASE/apps/$APP/dev/secrets -d '{"name":"DEMO_BUGS","value":"delete,count"}' >/dev/null

status_of() {  # waits until the release test has decided
  for _ in $(seq $WAIT); do
    S=$(api $BASE/releases/$1 | jq_ '["status"]'); E=$(api $BASE/releases/$1 | jq_ '["error"]')
    [[ $S =~ ^(blocked|ready|live|failed|rolled_back)$ || $E != None ]] && break; sleep 2
  done; echo $S
}
findings() { api $BASE/findings | python3 -c 'import sys,json;[print("     Finding:",f["severity"],f["status"],f["title"]) for f in json.load(sys.stdin)]'; }
R1=$(release v1.0.0 id)
expect "defective version blocked" "$(status_of $R1)" blocked
findings
expect "nothing in PROD" "$(api $BASE/apps/$APP | jq_ '["deployments"].__len__()')" 1

api -X PUT $BASE/apps/$APP/dev/secrets -d '{"name":"DEMO_BUGS","value":""}' >/dev/null
repo 'git commit -qm "Fix: delete and counter" --allow-empty && git tag v1.0.1'
R2=$(release v1.0.1 id)
S=$(status_of $R2); [ "$S" = ready ] && sleep 30 && S=$(status_of $R2)
expect "fix is live automatically" "$S" live
expect "PROD is the fix" "$(web $APP.apps.test /health)" "v1.0.1"
findings
