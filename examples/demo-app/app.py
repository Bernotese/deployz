"""Demo app for deployz: small todo list with switchable defects.

DEMO_BUGS: comma-separated list of delete, count, about, empty, crash, unhealthy
"""
import html, os, sqlite3
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs

VERSION = os.getenv("APP_VERSION", "dev")
BUGS = set(filter(None, os.getenv("DEMO_BUGS", "").split(",")))
DB = os.getenv("DB_PATH", "/data/todos.db")


def query(sql, *args):
    with closing(sqlite3.connect(DB)) as con, con:
        return con.execute(sql, args).fetchall()


def init():
    query("CREATE TABLE IF NOT EXISTS todo (id INTEGER PRIMARY KEY, title TEXT NOT NULL)")


def page():
    rows = query("SELECT id, title FROM todo ORDER BY id")
    items = "".join(
        f'<li>{html.escape(title)} <form method="post" action="/delete" style="display:inline">'
        f'<input type="hidden" name="id" value="{i}"><button>Delete</button></form></li>'
        for i, title in rows)
    count = max(len(rows) - 1, 0) if "count" in BUGS else len(rows)
    return ('<!doctype html><html lang="en"><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width"><title>Demo todos</title>'
            f'<h1>Todos ({html.escape(VERSION)})</h1><a href="/about">About</a>'
            '<form method="post" action="/add"><label>New todo <input name="title"></label>'
            f'<button>Add</button></form><ul>{items}</ul><p>Open: {count}</p></html>')


class Handler(BaseHTTPRequestHandler):
    def send(self, status, body="", headers=()):
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        for key, value in headers:
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body.encode())

    def do_GET(self):
        if self.path == "/health":
            return self.send(500 if "unhealthy" in BUGS else 200, VERSION)
        if self.path == "/":
            return self.send(200, page())
        if self.path == "/about" and "about" not in BUGS:
            return self.send(200, '<!doctype html><meta charset="utf-8"><p>Demo for deployz.</p><a href="/">Back</a>')
        self.send(404, "Not found")

    def do_POST(self):
        form = parse_qs(self.rfile.read(int(self.headers.get("Content-Length", 0))).decode())
        if self.path == "/add":
            title = form.get("title", [""])[0].strip()
            if "crash" in BUGS and len(title) > 50:
                print("ERROR unhandled exception in /add: title too long", flush=True)
                return self.send(500, "Internal error")
            if title or "empty" in BUGS:
                query("INSERT INTO todo (title) VALUES (?)", title)
        elif self.path == "/delete":
            todo_id = int(form.get("id", ["0"])[0])
            if "delete" in BUGS:
                todo_id += 1
            query("DELETE FROM todo WHERE id = ?", todo_id)
        else:
            return self.send(404, "Not found")
        self.send(303, headers=[("Location", "/")])


if __name__ == "__main__":
    init()
    ThreadingHTTPServer(("0.0.0.0", 8000), Handler).serve_forever()
