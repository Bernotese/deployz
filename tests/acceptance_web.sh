#!/bin/bash
# Acceptance: everything works without an agent. A real browser drives the dashboard; screenshots in $SHOTS.
export WAIT=300
source "$(dirname "$0")/lib.sh"
SHOTS=${SHOTS:-/tmp/dz-shots}; mkdir -p "$SHOTS"
dc exec -T -e DEPLOYZ_ADMIN_PASSWORD=acceptance-password core deployz setup >/dev/null
docker rm -f dz-browser >/dev/null 2>&1 || true
docker create --name dz-browser --network dz-accept_default --entrypoint node mcr.microsoft.com/playwright/mcp /tmp/test.js >/dev/null
docker cp tests/acceptance_web.js dz-browser:/tmp/test.js >/dev/null
RC=0; docker start -a dz-browser || RC=1
docker cp dz-browser:/tmp/app.png "$SHOTS/app.png" >/dev/null 2>&1 || true
docker cp dz-browser:/tmp/overview.png "$SHOTS/overview.png" >/dev/null 2>&1 || true
docker rm -f dz-browser >/dev/null
[ $RC = 0 ] || exit 1
expect "PROD is running" "$(web demo.apps.test /health)" "v1.0.0"
