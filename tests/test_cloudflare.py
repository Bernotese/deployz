import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import pytest

from deployz.cloudflare import Cloudflare


@pytest.fixture
def fake():
    records = {"gitlab.example.com": [{"type": "A", "content": "1.2.3.4"}]}
    posted = []

    class Handler(BaseHTTPRequestHandler):
        def reply(self, result):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps({"result": result}).encode())

        def do_GET(self):
            url = urlparse(self.path)
            name = parse_qs(url.query)["name"][0]
            if url.path == "/zones":
                return self.reply([{"id": "z1"}] if name == "example.com" else [])
            self.reply(records.get(name, []))

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            posted.append(body)
            records[body["name"]] = [body]
            self.reply(body)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield Cloudflare("t", f"http://127.0.0.1:{server.server_port}"), posted
    server.shutdown()


def test_wildcard_is_created_once_and_never_overwritten(fake, monkeypatch):
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    client, posted = fake
    assert "angelegt" in client.ensure_wildcard("apps.example.com", "10.0.0.5")
    assert "unverändert" in client.ensure_wildcard("apps.example.com", "10.0.0.9")
    assert len(posted) == 1 and posted[0]["proxied"] is False
    assert client.name_taken("gitlab.example.com") and not client.name_taken("demo.example.com")
