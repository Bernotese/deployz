#!/bin/bash
# Acceptance: a real Claude Code brings a release to PROD using MCP only. Needs a Claude login.
source "$(dirname "$0")/lib.sh"
printf '{"mcpServers":{"deployz":{"type":"http","url":"http://localhost:18000/mcp","headers":{"Authorization":"Bearer %s"}}}}' "$TOKEN" > /tmp/dz-mcp.json
NO_PROXY=localhost,127.0.0.1 no_proxy=localhost,127.0.0.1 timeout 250 claude -p \
  "Use only the deployz tools. Register the app 'demo' from file:///tmp/demo, deploy the tag v1.0.0, wait until the job has finished, promote the release to PROD with force=true (deliberately no test here), wait again and report in two sentences including the PROD URL." \
  --mcp-config /tmp/dz-mcp.json --strict-mcp-config --tools "" --allowedTools "mcp__deployz" --max-turns 30 < /dev/null
rm /tmp/dz-mcp.json
expect "PROD is running" "$(web demo.apps.test /health)" "v1.0.0"
