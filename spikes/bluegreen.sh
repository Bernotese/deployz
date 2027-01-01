#!/bin/bash
# Blue/green: each release is its own container; the route switches only after the health check passes.
cd "$(dirname "$0")"; mkdir -p routes
docker build -q -t todo:r1 app >/dev/null
docker rm -f spike-proxy rel-1 rel-2 rel-3 >/dev/null 2>&1
route(){ printf 'http:\n  routers:\n    todo: {rule: "Host(`todo.apps.test`)", service: todo}\n  services:\n    todo: {loadBalancer: {servers: [{url: "http://%s:8000"}]}}\n' "$1" > routes/.tmp; mv routes/.tmp routes/todo.yml; }
docker create --name spike-proxy --network spike-edge -p 8089:80 traefik:v3 --providers.file.directory=/routes --providers.file.watch=true --entrypoints.web.address=:80 >/dev/null
release(){ # name version broken
  docker run -d --name $1 --network spike-edge -e VERSION=$2 -e BROKEN=$3 --health-cmd 'wget -qO- http://127.0.0.1:8000/health' --health-interval 1s --health-retries 3 todo:r1 >/dev/null
  for i in $(seq 20); do s=$(docker inspect -f '{{.State.Health.Status}}' $1); [ $s != starting ] && break; sleep 1; done; echo "$1 $s"; [ $s = healthy ]; }
release rel-1 1 0; route rel-1
docker cp routes spike-proxy:/ ; docker start spike-proxy >/dev/null; sleep 2
( while :; do curl -s -m2 --noproxy '*' -o /dev/null -w '%{http_code}\n' -H 'Host: todo.apps.test' localhost:8089/health; sleep 0.05; done ) > codes.txt & L=$!
release rel-2 2 1 && { route rel-2; docker cp routes/todo.yml spike-proxy:/routes/; } || docker rm -f rel-2 >/dev/null
release rel-3 3 0 && { route rel-3; docker cp routes/todo.yml spike-proxy:/routes/; sleep 3; docker rm -f rel-1 >/dev/null; }
sleep 2; kill $L
echo "live: $(curl -s --noproxy '*' -H 'Host: todo.apps.test' localhost:8089/health)"; sort codes.txt | uniq -c
