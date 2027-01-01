"""HTTP proxy as the runner's only way out: Claude services and the app under test, nothing else."""
import select
import socket
import sys
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

CLAUDE_HOSTS = ("anthropic.com", "claude.ai", "claude.com")


class Target:
    def __init__(self, upstream: tuple[str, int] | None = None, methods: tuple[str, ...] | None = None,
                 page=None):
        self.upstream, self.methods, self.page = upstream, methods, page


class Egress:
    def __init__(self, parent: str = ""):
        self.targets: dict[str, Target] = {}
        self.parent = urllib.parse.urlsplit(parent) if parent else None  # upstream corporate proxy
        self.denied: list[str] = []

    def connect(self, host: str, port: int) -> socket.socket:
        if not self.parent:
            return socket.create_connection((host, port), timeout=30)
        sock = socket.create_connection((self.parent.hostname, self.parent.port or 80), timeout=30)
        sock.sendall(f"CONNECT {host}:{port} HTTP/1.1\r\nHost: {host}:{port}\r\n\r\n".encode())
        head = b""
        while b"\r\n\r\n" not in head:
            chunk = sock.recv(1)
            if not chunk:
                break
            head += chunk
        if b" 200" not in head.split(b"\r\n")[0]:
            sock.close()
            raise OSError("Der vorgelagerte Proxy lehnt die Verbindung ab.")
        return sock

    def serve(self, port: int = 3128, host: str = "0.0.0.0") -> ThreadingHTTPServer:
        egress = self

        class Handler(BaseHTTPRequestHandler):
            timeout = 600

            def log_message(self, *args):
                pass

            def deny(self, what: str, code: int = 403):
                egress.denied = [*egress.denied[-99:], what]
                print(f"egress: abgelehnt {what}", file=sys.stderr, flush=True)
                self.send_error(code, "Von deployz gesperrt")
                self.close_connection = True

            def do_CONNECT(self):
                host, _, port = self.path.rpartition(":")
                target = egress.targets.get(host)
                claude = any(host == h or host.endswith("." + h) for h in CLAUDE_HOSTS)
                # A tunnel cannot be checked for methods, so never for read-only targets.
                if port != "443" or not (claude or (target and target.upstream and not target.methods)):
                    return self.deny(self.path)
                try:
                    if claude:
                        upstream = egress.connect(host, 443)
                    else:
                        upstream = socket.create_connection(target.upstream, timeout=30)
                except OSError as error:
                    return self.deny(f"{self.path}: {error}", 502)
                self.send_response(200, "Connection established")
                self.end_headers()
                self.close_connection = True
                with upstream:
                    pipe(self.connection, upstream)

            def forward(self):
                url = urllib.parse.urlsplit(self.path)
                target = egress.targets.get(url.hostname or "")
                self.close_connection = True
                if url.scheme != "http" or not target:
                    return self.deny(self.path)
                if target.methods and self.command not in target.methods:
                    return self.deny(f"{self.command} {self.path}", 405)
                if target.page:
                    body = target.page().encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "text/plain; charset=utf-8")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    return self.wfile.write(body)
                if self.headers.get("Transfer-Encoding"):
                    return self.deny("chunked " + self.path, 411)
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                path = url.path or "/"
                lines = [f"{self.command} {path}{'?' + url.query if url.query else ''} HTTP/1.1",
                         f"Host: {url.netloc}", "Connection: close"]
                lines += [f"{k}: {v}" for k, v in self.headers.items()
                          if k.lower() not in ("host", "connection", "proxy-connection", "upgrade")]
                try:
                    with socket.create_connection(target.upstream, timeout=60) as upstream:
                        upstream.sendall(("\r\n".join(lines) + "\r\n\r\n").encode("latin-1") + body)
                        while chunk := upstream.recv(65536):
                            self.connection.sendall(chunk)
                except OSError as error:
                    self.deny(f"{self.path}: {error}", 502)

            do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = do_HEAD = do_OPTIONS = forward

        server = ThreadingHTTPServer((host, port), Handler)
        server.daemon_threads = True
        threading.Thread(target=server.serve_forever, daemon=True, name="egress").start()
        return server


def pipe(a: socket.socket, b: socket.socket):
    while True:
        readable, _, _ = select.select([a, b], [], [], 600)
        if not readable:
            return
        for source in readable:
            try:
                data = source.recv(65536)
                if not data:
                    return
                (b if source is a else a).sendall(data)
            except OSError:
                return
