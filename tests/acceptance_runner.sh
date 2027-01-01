#!/bin/bash
# Acceptance: the runner container is isolated (can be checked without a Claude login).
source "$(dirname "$0")/lib.sh"
for _ in $(seq 30); do docker exec deployz-runner true 2>/dev/null && break; sleep 1; done; sleep 2
inrunner() { docker exec deployz-runner python3 -c "
import sys,urllib.request as u,urllib.error as e
o=u.build_opener(u.ProxyHandler({'https':'http://core:3128','http':'http://core:3128'} if sys.argv[2]=='proxy' else {}))
try: o.open(sys.argv[1],timeout=15); print('reached')
except e.HTTPError as x: print('reached')
except Exception as x: print('blocked')
" "$@"; }
expect "runner responds (not signed in)" "$(api $BASE/runner | jq_ '["logged_in"]')" False
expect "no direct internet access" "$(inrunner https://example.com direct)" blocked
expect "no foreign pages through the proxy" "$(inrunner https://example.com proxy)" blocked
tunnel=$(docker exec deployz-runner python3 -c "
import http.client as h
c=h.HTTPConnection('core',3128,timeout=20); c.set_tunnel('api.anthropic.com',443)
try: c.connect(); print('open')
except OSError: print('blocked')")
expect "tunnel to the Claude API" "$tunnel" open
expect "no Docker socket" "$(docker exec deployz-runner sh -c 'test -e /var/run/docker.sock && echo present || echo none')" none
docker cp tests/browser_probe.py deployz-runner:/tmp/probe.py >/dev/null
out=$(timeout 90 docker exec deployz-runner python3 /tmp/probe.py http://nowhere.internal/)
self=$(timeout 90 docker exec deployz-runner python3 /tmp/probe.py http://localhost:8090/status)
if echo "$self" | grep -q logged_in; then echo "FAIL test browser reaches the runner: $self"; exit 1; else echo "ok   test browser cannot reach the runner"; fi
echo "$out" | grep -qi 'deployz gesperrt\|403' && echo "ok   browser starts and goes through the proxy" || { echo "FAIL browser: $out"; exit 1; }
docker exec deployz-runner claude --version
