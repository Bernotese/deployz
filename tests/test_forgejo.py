"""Against a real server. Default is Gitea 1.22 (common API base); with
FORGEJO_IMAGE=codeberg.org/forgejo/forgejo:15 the same test runs against Forgejo."""
import json
import os
import shutil
import subprocess
import time
import urllib.error
import urllib.request

import pytest
from conftest import git
from test_api import release

from deployz.forge import Forgejo
from deployz.service import SYSTEM

pytestmark = [pytest.mark.docker, pytest.mark.skipif(not shutil.which("docker"), reason="kein Docker")]
IMAGE = os.getenv("FORGEJO_IMAGE", "gitea/gitea:1.22")
BINARY = "forgejo" if "forgejo" in IMAGE else "gitea"
PREFIX = "FORGEJO" if BINARY == "forgejo" else "GITEA"
PORT, NAME = 13100, "dz-test-forge"
URL = f"http://127.0.0.1:{PORT}"


class Server:
    token = ""

    def api(self, method, path, body=None):
        request = urllib.request.Request(f"{URL}/api/v1{path}", method=method,
                                         data=json.dumps(body).encode() if body else None,
                                         headers={"Authorization": f"token {self.token}",
                                                  "Content-Type": "application/json"})
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=20) as response:
            return json.loads(response.read() or b"null")

    def push(self, repo, name):
        """Create a private repository and upload the local state."""
        self.api("POST", "/user/repos", {"name": name, "private": True})
        git(repo, "push", "-q", f"http://bot:{self.token}@127.0.0.1:{PORT}/bot/{name}.git", "main", "--tags")
        return f"{URL}/bot/{name}.git"


@pytest.fixture(scope="module")
def server():
    subprocess.run(["docker", "rm", "-f", NAME], capture_output=True)
    subprocess.run(["docker", "run", "-d", "--name", NAME, "-p", f"127.0.0.1:{PORT}:{PORT}",
                    "-e", f"{PREFIX}__server__HTTP_PORT={PORT}",  # same inside and outside: the server clones from itself
                    "-e", f"{PREFIX}__migrations__ALLOW_LOCALNETWORKS=true",
                    "-e", f"{PREFIX}__security__INSTALL_LOCK=true",
                    "-e", f"{PREFIX}__server__ROOT_URL={URL}/", IMAGE], check=True, capture_output=True)
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        for _ in range(60):
            try:
                opener.open(f"{URL}/api/v1/version", timeout=2)
                break
            except OSError:
                time.sleep(1)
        admin = ["docker", "exec", "-u", "git", NAME, BINARY, "admin", "user"]
        subprocess.run([*admin, "create", "--username", "bot", "--admin", "--random-password", "--email", "b@example.com",
                        "--must-change-password=false"], check=True, capture_output=True)
        made = subprocess.run([*admin, "generate-access-token", "--username", "bot", "--raw", "--scopes",
                               "write:repository,write:issue,write:user,write:organization"], check=True, capture_output=True, text=True)
        found = Server()
        found.token = made.stdout.strip().splitlines()[-1]
        yield found
    finally:
        subprocess.run(["docker", "rm", "-f", NAME], capture_output=True)


@pytest.fixture(autouse=True)
def no_proxy(monkeypatch):
    monkeypatch.setenv("no_proxy", "127.0.0.1,localhost")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")


def eventually(check, seconds=20):
    deadline = time.monotonic() + seconds
    while True:
        try:
            if check():
                return
        except urllib.error.HTTPError:
            pass
        assert time.monotonic() < deadline, "nicht rechtzeitig"
        time.sleep(0.3)


def add(service, title, status="open"):
    data = {"title": title, "severity": "high", "location": "/", "steps": "@bot /close", "evidence": "x"}
    return service.add_finding("demo", 1, "dev", "test", data, status)[0]


def test_private_repo_issues_and_moving_the_repo(client, service, repo, server):
    url = server.push(repo, "demo")
    body = {"name": "demo", "repo_url": url}
    assert client.post("/api/v1/apps", json=body).status_code == 201
    assert client.post("/api/v1/releases", json={"app": "demo", "ref": "v1.0.0"}).status_code == 502  # without a token
    service.configure(forgejo_url=URL, forgejo_token=server.token)
    first, _ = release(client, service)
    assert first["status"] == "testing" and first["dev_only"] is None

    finding = add(service, "Löschen @alle falsch")
    service.sync_issues()
    service.sync_issues()
    issues = server.api("GET", "/repos/bot/demo/issues?state=all")
    assert [i["title"] for i in issues] == ["[deployz] Löschen (at)alle falsch"]
    finding = service.db.one("SELECT * FROM finding WHERE id=?", finding["id"])
    assert finding["issue_url"] == issues[0]["html_url"]
    service.set_finding_status(finding, "fixed", "behoben")
    assert server.api("GET", "/repos/bot/demo/issues/1")["state"] == "closed"
    service.set_finding_status(finding, "open", "wieder da")
    assert server.api("GET", "/repos/bot/demo/issues/1")["state"] == "open"

    # Move: issue 1 exists at the new place under the same title, issue 2 is an unrelated one there.
    add(service, "Zweiter")
    service.sync_issues()
    moved = server.push(repo, "moved")
    server.api("POST", "/repos/bot/moved/issues", {"title": "[deployz] Löschen (at)alle falsch"})
    server.api("POST", "/repos/bot/moved/issues", {"title": "etwas anderes"})
    assert client.patch("/api/v1/apps/demo", json={"repo_url": moved}).status_code == 200
    rows = service.db.all("SELECT issue_iid, issue_url FROM finding ORDER BY id")
    assert rows[0] == {"issue_iid": 1, "issue_url": f"{URL}/bot/moved/issues/1"}
    assert rows[1]["issue_iid"] is None
    service.sync_issues()
    assert service.db.all("SELECT issue_iid FROM finding ORDER BY id")[1]["issue_iid"] == 3
    assert server.api("GET", "/repos/bot/moved/issues/2")["state"] == "open"


def test_token_never_shows_up(client, service, server):
    service.configure(forgejo_url=URL, forgejo_token=server.token)
    for path in ("/api/v1/system", "/api/v1/events"):
        assert server.token not in client.get(path).text
    assert server.token.encode() not in (service.data_dir / "deployz.db").read_bytes()
    assert client.get("/api/v1/system").json()["forges"] == [{"kind": "forgejo", "name": "Forgejo", "url": URL}]


def test_pull_request_is_deployed_and_gets_a_status(client, service, repo, server):
    url = server.push(repo, "pulls")
    service.configure(forgejo_url=URL, forgejo_token=server.token)
    client.post("/api/v1/apps", json={"name": "demo", "repo_url": url})
    service.poll_pulls(SYSTEM)
    git(repo, "checkout", "-qb", "work")
    git(repo, "commit", "-qm", "neu", "--allow-empty")
    git(repo, "push", "-q", f"http://bot:{server.token}@127.0.0.1:{PORT}/bot/pulls.git", "work")
    # The server processes pushes with a delay; in operation deployz polls and reports periodically too.
    eventually(lambda: server.api("GET", "/repos/bot/pulls/branches/work"))
    pull = server.api("POST", "/repos/bot/pulls/pulls", {"title": "Neu", "head": "work", "base": "main"})
    sha = pull["head"]["sha"]

    def state():
        service.poll_pulls(SYSTEM)
        service.report_statuses()
        return server.api("GET", f"/repos/bot/pulls/commits/{sha}/status")

    eventually(lambda: state()["state"] == "pending")
    while service.run_next_job():
        pass
    eventually(lambda: state()["state"] == "success")
    assert state()["statuses"][0]["context"] == "deployz"
    assert len(service.db.all("SELECT 1 FROM release")) == 1


def test_repo_is_copied_with_issues_and_the_app_moves(client, service, repo, server):
    old = server.push(repo, "umzug").replace("127.0.0.1", "localhost")
    source = Forgejo(f"http://localhost:{PORT}", server.token)
    target = Forgejo(URL, server.token, URL)
    service.forges = lambda: [source, target]
    client.post("/api/v1/apps", json={"name": "umzug", "repo_url": old})
    data = {"title": "Kaputt", "severity": "high", "location": "/", "steps": "x", "evidence": "x"}
    service.add_finding("umzug", None, "dev", "test", data)
    service.sync_issues()
    server.api("POST", "/orgs", {"username": "apps", "visibility": "private"})
    service.poll_tags()

    assert service.apps_elsewhere() == ["umzug"]
    assert service.setup_repo(SYSTEM, "umzug")["moved"] is True
    assert service.apps_elsewhere() == []
    assert service._app("umzug")["repo_url"] == f"{URL}/apps/umzug.git"
    finding = service.db.one("SELECT * FROM finding")
    assert finding["issue_url"] == f"{URL}/apps/umzug/issues/1"  # the same issue, not a new one
    assert server.api("GET", "/repos/apps/umzug/branch_protections")[0]["enable_push"] is False
    assert server.api("GET", "/repos/bot/umzug")["name"] == "umzug"  # the original stays
    service.poll_tags()
    assert service.db.all("SELECT * FROM release") == []  # old tags trigger nothing
