import json

from conftest import git
from test_api import register

from deployz import auth

HEADERS = {"Accept": "application/json, text/event-stream", "MCP-Protocol-Version": "2025-06-18"}


def rpc(client, method, params=None, **headers):
    return client.post("/mcp", headers={**HEADERS, **headers},
                       json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}})


def call(client, tool, arguments=None, **headers):
    result = rpc(client, "tools/call", {"name": tool, "arguments": arguments or {}}, **headers).json()["result"]
    return result.get("isError", False), result["content"][0]["text"]


def test_needs_token(client):
    assert rpc(client, "tools/list", Authorization="").status_code == 401


def test_release_via_mcp_and_roles(client, service, repo):
    tools = {t["name"]: t for t in rpc(client, "tools/list").json()["result"]["tools"]}
    assert {"register_app", "create_release", "promote_release", "rollback", "get_logs"} <= set(tools)
    assert tools["create_release"]["inputSchema"]["required"] == ["app", "ref"]

    error, _ = call(client, "register_app", {"name": "demo", "repo_url": repo.as_uri()})
    assert not error
    reader = "Bearer " + auth.create_token(service.db, "reader", "read")
    error, text = call(client, "create_release", {"app": "demo", "ref": "v1.0.0"}, Authorization=reader)
    assert error and "deploy-dev" in text

    error, text = call(client, "create_release", {"app": "demo", "ref": "v1.0.0"})
    assert not error, text
    while service.run_next_job():
        pass
    error, text = call(client, "get_job", {"job_id": json.loads(text)["job_id"]})
    assert json.loads(text)["status"] == "succeeded"


def test_only_new_version_tags_become_releases(client, service, repo):
    register(client, repo)
    service.poll_tags()
    assert client.get("/api/v1/apps/demo/releases").json() == []
    for tag in ("v1.2.0", "v1.10.0", "nightly"):
        git(repo, "commit", "-qm", tag, "--allow-empty")
        git(repo, "tag", tag)
    service.poll_tags()
    service.poll_tags()
    assert [r["ref"] for r in client.get("/api/v1/apps/demo/releases").json()] == ["v1.10.0"]
