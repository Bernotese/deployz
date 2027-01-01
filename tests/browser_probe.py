"""In the runner container: starts the browser like a test run and opens a page through the egress proxy."""
import json
import subprocess
import sys

sys.path.insert(0, "/opt")
import runner  # noqa: E402

calls = [
    {"id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26", "capabilities": {},
                                                 "clientInfo": {"name": "probe", "version": "1"}}},
    {"method": "notifications/initialized"},
    {"id": 2, "method": "tools/call", "params": {"name": "browser_navigate",
                                                 "arguments": {"url": sys.argv[1]}}},
]
browser = subprocess.Popen(runner.BROWSER + ["--proxy-server", runner.PROXY, "--proxy-bypass", "<-loopback>"],
                           stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
for call in calls:
    browser.stdin.write(json.dumps({"jsonrpc": "2.0", **call}) + "\n")
    browser.stdin.flush()
for line in browser.stdout:
    answer = json.loads(line)
    if answer.get("id") == 2:
        print(json.dumps(answer)[:600])
        break
browser.kill()
