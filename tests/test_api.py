import pytest

from deployz import auth
from deployz.errors import DeployzError
from deployz.spec import inside, load

from conftest import git


def register(client, repo, name="demo"):
    return client.post("/api/v1/apps", json={"name": name, "repo_url": repo.as_uri()})


def release(client, service, ref="v1.0.0"):
    created = client.post("/api/v1/releases", json={"app": "demo", "ref": ref})
    assert created.status_code == 202, created.text
    while service.run_next_job():
        pass
    return client.get(f"/api/v1/releases/{created.json()['id']}").json(), created.json()


def test_starts_empty_and_needs_token(client):
    assert client.get("/api/v1/apps").json() == []
    assert client.get("/api/v1/apps", headers={"Authorization": "Bearer nope"}).status_code == 401
    assert client.get("/health", headers={"Authorization": ""}).status_code == 200


def test_release_reaches_dev_once(client, service, repo):
    assert register(client, repo).status_code == 201
    result, created = release(client, service)
    assert result["status"] == "testing", result
    app = client.get("/api/v1/apps/demo").json()
    assert app["deployments"][0]["state"] == "running"
    again = client.post("/api/v1/releases", json={"app": "demo", "ref": "v1.0.0"}).json()
    assert again["id"] == created["id"] and not again["created_new"]


def test_failed_release_can_be_retried(client, service, repo):
    register(client, repo)
    service.docker.fail_health = True
    result, _ = release(client, service)
    assert result["status"] == "failed" and "Healthcheck" in result["error"]
    service.docker.fail_health = False
    result, created = release(client, service)
    assert created["created_new"] and result["status"] == "testing"


def test_secrets_are_write_only_encrypted_escaped_and_masked(client, service, repo):
    register(client, repo)
    value = "s3cr3t-value"
    body = {"name": "DEMO_BUGS", "value": value}
    assert client.put("/api/v1/apps/demo/dev/secrets", json=body).status_code == 204
    assert value not in client.get("/api/v1/apps/demo").text
    assert value.encode() not in service.db.one("SELECT value FROM secret")["value"]
    release(client, service)
    assert service.docker.web("demo", "dev")["environment"]["DEMO_BUGS"] == value
    assert client.get("/api/v1/apps/demo/dev/logs").text == "web | token=***"
    client.put("/api/v1/apps/demo/dev/secrets", json={"name": "DEMO_BUGS", "value": "a$HOME"})
    client.post("/api/v1/apps/demo/dev/restart")
    assert service.docker.web("demo", "dev")["environment"]["DEMO_BUGS"] == "a$$HOME"


def test_roles_and_app_binding(client, service, repo):
    register(client, repo)
    register(client, repo, "other")
    token = auth.create_token(service.db, "agent", "deploy-dev", "demo")
    agent = {"Authorization": f"Bearer {token}"}
    assert [a["name"] for a in client.get("/api/v1/apps", headers=agent).json()] == ["demo"]
    assert client.get("/api/v1/apps/other", headers=agent).status_code == 403
    assert client.post("/api/v1/apps/demo/prod/stop", headers=agent).status_code == 403
    assert client.delete("/api/v1/apps/demo?confirm=demo", headers=agent).status_code == 403
    assert client.put("/api/v1/apps/demo/prod/secrets", headers=agent,
                      json={"name": "A", "value": "b"}).status_code == 403
    assert client.post("/api/v1/releases", headers=agent, json={"app": "demo", "ref": "v1.0.0"}).status_code == 202
    assert all(e["app"] == "demo" for e in client.get("/api/v1/events", headers=agent).json())


def test_remove_needs_confirmation(client, repo):
    register(client, repo)
    assert client.delete("/api/v1/apps/demo").status_code == 400
    assert client.delete("/api/v1/apps/demo?confirm=demo").status_code == 204
    assert client.get("/api/v1/apps").json() == []


@pytest.mark.parametrize("body", [
    {"name": "x-dev", "repo_url": "https://h/r.git"},
    {"name": "deployz", "repo_url": "https://h/r.git"},
    {"name": "ok", "repo_url": "ext::sh -c id"},
    {"name": "ok", "repo_url": "https://h/r.git", "path": "../.."},
])
def test_rejects_bad_apps(client, body):
    assert client.post("/api/v1/apps", json=body).status_code == 400


def test_bad_ref_and_interrupted_job(client, service, repo):
    register(client, repo)
    assert client.post("/api/v1/releases", json={"app": "demo", "ref": "--upload-pack=id"}).status_code == 400
    assert client.post("/api/v1/releases", json={"app": "demo", "ref": "v9"}).status_code == 404
    created = client.post("/api/v1/releases", json={"app": "demo", "ref": "main"}).json()
    service.db.run("UPDATE job SET status='running'")
    service.recover()
    assert client.get(f"/api/v1/releases/{created['id']}").json()["status"] == "failed"


def test_repo_paths_cannot_escape(tmp_path, repo):
    (repo / "link").symlink_to(tmp_path)
    with pytest.raises(DeployzError):
        inside(repo, "link")
    spec = repo / "deployz.yaml"
    spec.write_text(spec.read_text().replace("build: .", "build: ../"))
    with pytest.raises(DeployzError):
        load(repo, ".")
    spec.write_text(spec.read_text().replace("build: ../", "build: .\n  privileged: true"))
    with pytest.raises(DeployzError):
        load(repo, ".")