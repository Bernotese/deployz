#!/bin/bash
# A headless Claude Code agent tests the app like a user (Playwright MCP) and reads its logs.
cd "$(dirname "$0")"
docker rm -f spike-app >/dev/null 2>&1; docker run -d --name spike-app --network spike-edge todo:r1 >/dev/null
echo '{"mcpServers":{"browser":{"command":"docker","args":["run","-i","--rm","--init","--network","spike-edge","mcr.microsoft.com/playwright/mcp"]}}}' > mcp.json
S='{"type":"object","properties":{"findings":{"type":"array","items":{"type":"object","properties":{"title":{"type":"string"},"severity":{"type":"string"},"steps":{"type":"string"},"evidence":{"type":"string"}},"required":["title","severity","steps","evidence"]}},"verdict":{"type":"string","enum":["pass","fail"]}},"required":["findings","verdict"]}'
timeout 280 claude -p "Test the todo web app at http://spike-app:8000 like a real user with the browser tools: add, delete, follow links, try edge cases. Afterwards check the server logs with: docker logs spike-app. Report only defects you actually observed." \
 --mcp-config mcp.json --strict-mcp-config --allowedTools "mcp__browser" "Bash(docker logs spike-app*)" --json-schema "$S" --output-format json --max-turns 40 < /dev/null > result.json
