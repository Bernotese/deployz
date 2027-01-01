"""Status API for external services."""
import json
import sqlite3

from test_api import register, release
from test_prod import commit, promote, run

from deployz import auth
from deployz.db import DB

SECRET = "s3cr3t-value"


def token(service, role="status", app=None, name="dashboard"):
    return {"Authorization": f"Bearer {auth.create_token(service.db, name, role, app)}"}


def apps(client, headers):
    response = client.get("/api/v1/status/apps", headers=headers)
    assert response.status_code == 200, response.text
    return {entry["name"]: entry for entry in response.json()["apps"]}


def live(client, service, repo):
    register(client, repo)
    client.put("/api/v1/apps/demo/prod/secrets", json={"name": "DEMO_BUGS", "value": SECRET})
    first, _ = release(client, service)
    promote(client, service, first["id"])
    return first


def test_tokens_valid_wrong_revoked_and_without_right(client, service):
    headers = token(service)
    assert client.get("/api/v1/status/system", headers=headers).status_code == 200
    for bad in ("", "Bearer nope"):
        response = client.get("/api/v1/status/apps", headers={"Authorization": bad}, follow_redirects=False)
        assert response.status_code == 401 and response.json()["error"]["code"] == "unauthorized"
    # A status token may do nothing else, in particular read no logs.
    for path in ("/api/v1/apps", "/api/v1/system", "/api/v1/findings", "/api/v1/events", "/api/v1/apps/x/prod/logs"):
        assert client.get(path, headers=headers).status_code == 403, path
    assert client.post("/api/v1/releases", headers=headers, json={"app": "x", "ref": "v1"}).status_code == 403
    client.delete("/api/v1/tokens/dashboard")
    assert client.get("/api/v1/status/apps", headers=headers).status_code == 401


def test_errors_are_json_and_nothing_redirects_or_writes(client, service):
    headers = token(service)
    for method, path, status, code in (("GET", "/api/v1/status/apps/", 404, "not_found"),
                                       ("GET", "/api/v1/status/nope", 404, "not_found"),
                                       ("POST", "/api/v1/status/apps", 405, "method_not_allowed")):
        response = client.request(method, path, headers=headers, follow_redirects=False)
        assert response.status_code == status and response.json()["error"]["code"] == code, path


def test_running_app_without_health_check_and_no_secrets(client, service, repo):
    live(client, service, repo)
    headers = token(service)
    entry = apps(client, headers)["demo"]
    assert entry["status"] == "running" and entry["health"]["status"] == "healthy"
    assert entry["version"] == "v1.0.0" and entry["update"] == {"available": False, "version": None}
    assert entry["last_deployment"]["status"] == "succeeded" and entry["health"]["checked_at"].endswith("Z")
    assert entry["url"] is None and entry["manage_url"] is None  # unknown without a domain and server IP

    spec = repo / "deployz.yaml"
    text = spec.read_text()
    assert "  health: /health\n" in text
    spec.write_text(text.replace("  health: /health\n", "") + "icon: grafana\ndescription: Testapp\n")
    from conftest import git
    git(repo, "commit", "-qam", "ohne health")
    git(repo, "tag", "v2.0.0")
    second, _ = release(client, service, "v2.0.0")
    promote(client, service, second["id"])
    entry = apps(client, headers)["demo"]
    assert entry["health"]["status"] == "none" and entry["icon"] == "grafana" and entry["description"] == "Testapp"

    service.configure(base_domain="example.com")
    body = client.get("/api/v1/status/apps", headers=headers).text
    for forbidden in (SECRET, "DEMO_BUGS", "file://", str(repo), "repo_url", "secret"):
        assert forbidden not in body, forbidden
    assert apps(client, headers)["demo"]["url"] == "http://demo.example.com"


def test_stopped_failed_and_unhealthy(client, service, repo):
    live(client, service, repo)
    headers = token(service)
    entry_id = apps(client, headers)["demo"]["id"]
    client.post("/api/v1/apps/demo/prod/stop")
    stopped = apps(client, headers)["demo"]
    assert (stopped["status"], stopped["health"]["status"]) == ("stopped", "unknown")
    client.post("/api/v1/apps/demo/prod/start")
    assert apps(client, headers)["demo"]["status"] == "unknown"  # not checked again yet

    service.docker.log_text = ""
    service.watch_once()
    assert apps(client, headers)["demo"]["status"] == "running"
    service.docker.fail_health = True
    service.watch_once()
    assert apps(client, headers)["demo"]["status"] == "degraded"
    service.docker.fail_health = False
    service.watch_once()

    commit(repo, "v2.0.0")
    second, _ = release(client, service, "v2.0.0")
    service.docker.fail_health = True
    promote(client, service, second["id"])
    entry = apps(client, headers)["demo"]
    assert entry["last_deployment"]["status"] == "failed" and entry["version"] == "v1.0.0"
    assert entry["status"] == "running" and entry["id"] == entry_id
    assert "Healthcheck" not in json.dumps(entry)  # no internal error texts

    service.db.run("UPDATE health SET checked='2020-01-01T00:00:00+00:00'")
    stale = apps(client, headers)["demo"]
    assert (stale["status"], stale["health"]["status"]) == ("unknown", "unknown")


def test_first_deployment_failed_and_app_bound_token(client, service, repo):
    register(client, repo)
    register(client, repo, "other")
    service.docker.fail_health = True
    release(client, service)
    seen = apps(client, token(service, app="demo"))
    assert set(seen) == {"demo", "demo (dev)"} and seen["demo (dev)"]["status"] == "failed"
    assert seen["demo"]["status"] == "unknown" and seen["demo"]["version"] is None
    fields = set(seen["demo"])
    assert fields == set(seen["demo (dev)"])  # fields are never missing


def test_upgrade_adds_stable_ids(tmp_path):
    path = tmp_path / "old.db"
    old = sqlite3.connect(path)
    old.executescript("CREATE TABLE app (name TEXT PRIMARY KEY, repo_url TEXT, path TEXT, dev_port INTEGER, "
                      "prod_port INTEGER, auto_release INTEGER, promotion TEXT, daily_check INTEGER, created TEXT);"
                      "INSERT INTO app (name) VALUES ('alt');")
    old.commit()
    old.close()
    first = DB(path)
    again = DB(path)
    assert first.one("SELECT uid FROM app")["uid"] == again.one("SELECT uid FROM app")["uid"] is not None
    assert first.setting("instance_id") == again.setting("instance_id")
