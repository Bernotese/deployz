import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from deployz.egress import Egress, Target


class Echo(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(f"{self.command} {self.path} {self.headers['Host']}".encode())

    do_POST = do_GET

    def log_message(self, *args):
        pass


@pytest.fixture
def proxy(monkeypatch):
    monkeypatch.delenv("no_proxy", raising=False)
    monkeypatch.delenv("NO_PROXY", raising=False)
    app = ThreadingHTTPServer(("127.0.0.1", 0), Echo)
    threading.Thread(target=app.serve_forever, daemon=True).start()
    egress = Egress()
    server = egress.serve(0, "127.0.0.1")
    upstream = ("127.0.0.1", app.server_port)
    egress.targets = {"demo-dev.internal": Target(upstream), "ro.internal": Target(upstream, ("GET", "HEAD")),
                      "logs.internal": Target(page=lambda: "logzeile")}
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({"http": f"127.0.0.1:{server.server_port}"}))

    def fetch(url, data=None):
        try:
            with opener.open(url, data, timeout=5) as response:
                return response.read().decode()
        except urllib.error.HTTPError as error:
            return error.code

    yield fetch
    server.shutdown()
    app.shutdown()


def test_only_listed_targets_and_methods(proxy):
    assert proxy("http://demo-dev.internal/a?b=1") == "GET /a?b=1 demo-dev.internal"
    assert proxy("http://demo-dev.internal/add", b"x") == "POST /add demo-dev.internal"
    assert proxy("http://logs.internal/") == "logzeile"
    assert proxy("http://ro.internal/add", b"x") == 405
    assert proxy("http://demo.internal/") == 403
    assert proxy("http://169.254.169.254/latest") == 403
