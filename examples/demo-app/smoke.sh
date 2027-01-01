#!/bin/sh
# Builds the demo app and checks it without and with defects.
set -eu
cd "$(dirname "$0")"
docker build -q -t deployz-demo . >/dev/null
trap 'docker rm -f demo-smoke >/dev/null 2>&1' EXIT
req() { docker exec demo-smoke python -c "
import sys,urllib.request as u,urllib.parse as p,urllib.error as e
d=sys.argv[2].encode() if len(sys.argv)>2 else None
try: r=u.urlopen('http://127.0.0.1:8000'+sys.argv[1],d); print(r.status, r.read().decode())
except e.HTTPError as x: print(x.code)
" "$@"; }
start() {
  docker rm -f demo-smoke >/dev/null 2>&1 || true
  docker run -d --name demo-smoke -e DEMO_BUGS="$1" deployz-demo >/dev/null
  sleep 2; docker exec demo-smoke python seed.py
}
check() { if printf '%s' "$2" | grep -q -- "$3"; then echo "ok   $1"; else echo "FAIL $1"; exit 1; fi; }

start ""
check health "$(req /health)" '^200'
check seed "$(req /)" 'Open: 3'
check escaping "$(req /add 'title=<b>x</b>')" '&lt;b&gt;'
check delete "$(req /delete id=1 | grep -c 'milk' || true)" '^0'
check about "$(req /about)" '^200'

start delete,count,about,empty,crash,unhealthy
check bug-unhealthy "$(req /health)" '^500'
check bug-count "$(req /)" 'Open: 2'
check bug-delete "$(req /delete id=1)" 'milk'
check bug-about "$(req /about)" '^404'
check bug-empty "$(req /add 'title=')" 'Open: 2'
check bug-crash "$(req /add "title=$(printf 'a%.0s' $(seq 60))")" '^500'
