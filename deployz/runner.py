"""Test runner: small HTTP service around the unmodified Claude Code program. Standard library only.

It gets a job from deployz, gives Claude nothing but the browser tools and returns the structured
result. It has neither Docker nor secrets; the login belongs to the user (`claude auth login` in this
container) and is neither read nor passed on here.
"""
import json
import os
import subprocess
import tempfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

CLAUDE = os.getenv("CLAUDE_BIN", "claude")
BROWSER = json.loads(os.getenv("PLAYWRIGHT_CMD") or
                     '["node","/app/cli.js","--headless","--isolated","--no-sandbox","--browser","chromium"]')
PROXY = os.getenv("BROWSER_PROXY", "http://core:3128")
# These tools run arbitrary code or read the runner's files: never for content of foreign pages.
FORBIDDEN = ["browser_run_code_unsafe", "browser_evaluate", "browser_file_upload", "browser_drop"]


def command(job: dict, config: str) -> list[str]:
    args = [CLAUDE, "-p", "--output-format", "json", "--json-schema", json.dumps(job["schema"]),
            "--tools", "", "--strict-mcp-config", "--no-session-persistence",
            "--max-turns", str(int(job.get("max_turns", 60)))]
    if job.get("browser"):
        args += ["--mcp-config", config, "--allowedTools", "mcp__browser",
                 "--disallowedTools", *[f"mcp__browser__{name}" for name in FORBIDDEN]]
    return args


def run(job: dict) -> dict:
    with tempfile.TemporaryDirectory() as tmp:
        config = os.path.join(tmp, "mcp.json")
        # <-loopback>: localhost goes through the proxy too, so the page cannot reach the runner itself.
        browser = BROWSER + ["--proxy-server", PROXY, "--proxy-bypass", "<-loopback>"]
        if job.get("ignore_https_errors"):
            browser.append("--ignore-https-errors")
        with open(config, "w") as handle:
            json.dump({"mcpServers": {"browser": {"command": browser[0], "args": browser[1:]}}}, handle)
        try:
            done = subprocess.run(command(job, config), input=job["prompt"], cwd=tmp, capture_output=True,
                                  text=True, timeout=int(job.get("timeout", 900)))
        except subprocess.TimeoutExpired:
            return {"error": "Zeitlimit des Testlaufs erreicht."}
    try:
        result = json.loads(done.stdout)
    except json.JSONDecodeError:
        return {"error": f"Claude lieferte keine Antwort: {(done.stderr or done.stdout)[-500:]}"}
    if done.returncode or result.get("is_error") or "structured_output" not in result:
        return {"error": f"Testlauf abgebrochen ({result.get('subtype')}): {str(result.get('result'))[:500]}"}
    return {"output": result["structured_output"], "turns": result.get("num_turns")}


def status() -> dict:
    try:
        done = subprocess.run([CLAUDE, "auth", "status"], capture_output=True, text=True, timeout=30)
        data = json.loads(done.stdout)
        return {"logged_in": bool(data.get("loggedIn")), "method": data.get("authMethod")}
    except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError) as error:
        return {"logged_in": False, "error": str(error)[:200]}


class Handler(BaseHTTPRequestHandler):
    def reply(self, data: dict, code: int = 200):
        body = json.dumps(data).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def trusted(self) -> bool:
        """Custom header: a foreign page cannot set it without CORS permission."""
        if self.headers.get("X-Deployz") == "1":
            return True
        self.reply({"error": "verboten"}, 403)
        return False

    def do_GET(self):
        if not self.trusted():
            return
        self.reply(status() if self.path == "/status" else {"error": "unbekannt"},
                   200 if self.path == "/status" else 404)

    def do_POST(self):
        if not self.trusted():
            return
        if self.path != "/run":
            return self.reply({"error": "unbekannt"}, 404)
        self.reply(run(json.loads(self.rfile.read(int(self.headers["Content-Length"])))))


if __name__ == "__main__":
    ThreadingHTTPServer((os.getenv("RUNNER_HOST", "0.0.0.0"), int(os.getenv("RUNNER_PORT", "8090"))),
                        Handler).serve_forever()
