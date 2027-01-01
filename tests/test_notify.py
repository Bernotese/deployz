"""Telegram against a fake server."""
import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from test_api import register, release
from test_prod import commit, promote, run
from test_web import login

TOKEN = "123456:" + "A" * 30


@pytest.fixture
def telegram(service, monkeypatch):
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    state = {"sent": [], "fail": False}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if state["fail"]:
                self.send_response(401)
                self.end_headers()
                return
            if self.path.endswith("/getUpdates"):
                result = [{"message": {"chat": {"id": 42, "first_name": "Ada", "type": "private"}}}]
            else:
                state["sent"].append(body["text"])
                result = {}
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps({"result": result}).encode())

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    service.telegram_api = f"http://127.0.0.1:{server.server_port}"
    yield state
    server.shutdown()


def enable(client):
    assert client.put("/api/v1/notifications", json={"token": TOKEN, "chat_id": "42"}).status_code == 204


def messages(service, telegram):
    service.send_notifications()
    found, telegram["sent"] = telegram["sent"], []
    return found


def test_only_prod_is_reported(client, service, repo, telegram):
    enable(client)
    register(client, repo)
    first, _ = release(client, service)
    service.add_finding("demo", first["id"], "dev", "test",
                        {"title": "nur dev", "severity": "high", "location": "/", "steps": "s", "evidence": "e"})
    assert messages(service, telegram) == []

    promote(client, service, first["id"])
    assert "neu in PROD deployt, Version v1.0.0" in messages(service, telegram)[0]

    commit(repo, "v2.0.0")
    second, _ = release(client, service, "v2.0.0")
    assert messages(service, telegram) == []
    promote(client, service, second["id"])
    assert "v1.0.0 → v2.0.0" in messages(service, telegram)[0]

    client.post("/api/v1/apps/demo/prod/rollback")
    run(service)
    assert "zurückgerollt" in messages(service, telegram)[0]


def test_failed_update_and_outage_and_recovery(client, service, repo, telegram):
    enable(client)
    register(client, repo)
    first, _ = release(client, service)
    promote(client, service, first["id"])
    commit(repo, "v2.0.0")
    second, _ = release(client, service, "v2.0.0")
    messages(service, telegram)
    service.docker.log_text = ""

    service.docker.fail_health = True
    promote(client, service, second["id"])
    text = messages(service, telegram)[0]
    assert "fehlgeschlagen" in text and "vorherige Version läuft weiter" in text

    service.watch_once()
    service.watch_once()
    service.watch_once()
    outage = messages(service, telegram)
    assert len(outage) == 1 and "PROD ist nicht erreichbar" in outage[0]
    service.docker.fail_health = False
    service.watch_once()
    assert "wieder erreichbar" in messages(service, telegram)[0]


def test_send_errors_are_retried_and_never_leak_the_token(client, service, telegram):
    enable(client)
    telegram["fail"] = True
    service.notify("demo", "hallo")
    service.send_notifications()
    status = client.get("/api/v1/notifications")
    assert status.json()["pending"] == 1 and "401" in status.json()["last_error"]
    assert TOKEN not in status.text and TOKEN not in client.post("/api/v1/notifications/test").text
    telegram["fail"] = False
    assert messages(service, telegram) == ["hallo"]
    assert TOKEN.encode() not in (service.data_dir / "deployz.db").read_bytes()


def test_setup_in_the_dashboard(client, service, telegram):
    csrf = login(client, service)

    def do(action, **fields):
        return client.post("/ui/action", data={"csrf": csrf, "action": action, **fields}).text

    assert "Telegram gespeichert" in do("telegram", bot_token=TOKEN, chat_id="")
    assert "42 (Ada)" in do("telegram_chats")
    do("telegram", bot_token="", chat_id="42")
    assert "Testnachricht gesendet" in do("telegram_test")
    assert "Testnachricht" in telegram["sent"][0]
    assert TOKEN not in client.get("/ui/system").text
    do("telegram_off")
    assert service.telegram() is None


def test_rejects_bad_values(client):
    for body in ({"token": "abc"}, {"chat_id": "drop table"}):
        assert client.put("/api/v1/notifications", json=body).status_code == 400
