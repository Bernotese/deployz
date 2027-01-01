import json

from test_api import register, release
from test_prod import commit, run, status

from deployz import auth
from deployz.forge import block


def finding(title, severity="high"):
    return {"title": title, "severity": severity, "location": "/", "steps": "klicken", "evidence": "gesehen"}


class FakeRunner:
    def __init__(self, service, *answers):
        self.answers, self.jobs, self.service, self.allowed = list(answers), [], service, []

    def status(self):
        return {"logged_in": True}

    def run(self, job):
        self.jobs.append(job)
        self.allowed.append(sorted(self.service.egress.targets))
        return {"output": self.answers.pop(0)}


class FakeGitLab:
    def __init__(self):
        self.issues, self.states = [], []

    def project(self, url):
        return "g/demo"

    def create_issue(self, project, title, text):
        self.issues.append(title)
        return {"number": len(self.issues), "url": f"https://gl/{len(self.issues)}"}

    def comment(self, *args):
        pass

    def set_open(self, project, number, is_open):
        self.states.append((number, "open" if is_open else "close"))


def setup(client, service, repo, *answers):
    service.runner = FakeRunner(service, *answers)
    gitlab = FakeGitLab()
    service.forge_for = lambda url: gitlab
    register(client, repo)
    client.patch("/api/v1/apps/demo", json={"promotion": "auto"})
    return gitlab


def test_bug_blocks_and_fix_goes_live(client, service, repo):
    gitlab = setup(
        client, service, repo,
        {"findings": [finding("Löschen falsch"), finding("favicon", "low")], "checked": []},
        {"findings": [], "checked": [{"id": 1, "present": True}]},
    )
    first, _ = release(client, service)
    assert status(client, first["id"]) == "blocked"
    assert gitlab.issues == ["[deployz] Löschen falsch", "[deployz] favicon"]
    assert service.deployment("demo", "prod") is None
    assert service.runner.allowed[0] == ["demo-dev.internal", "logs.internal"]
    assert service.egress.targets == {}
    assert client.post(f"/api/v1/releases/{first['id']}/promote").status_code == 409

    commit(repo, "v1.0.1")
    service.runner.answers = [{"findings": [], "checked": [{"id": 1, "present": False}, {"id": 2, "present": True}]}]
    second, _ = release(client, service, "v1.0.1")
    run(service)
    assert status(client, second["id"]) == "live"
    assert gitlab.states == [(1, "close")]


def test_unreproducible_blocker_needs_a_human(client, service, repo):
    gitlab = setup(client, service, repo,
                   {"findings": [finding("wackelig")], "checked": []},
                   {"findings": [], "checked": [{"id": 1, "present": False}]})
    first, _ = release(client, service)
    assert status(client, first["id"]) == "ready"
    assert client.get("/api/v1/findings").json()[0]["status"] == "unconfirmed"
    assert gitlab.issues == [] and service.deployment("demo", "prod") is None


def test_broken_run_is_never_a_pass(client, service, repo):
    setup(client, service, repo, {"verdict": "pass"})
    first, _ = release(client, service)
    result = client.get(f"/api/v1/releases/{first['id']}").json()
    assert result["status"] == "testing" and "Ungültiges Testergebnis" in result["error"]
    service.runner.answers = [{"findings": [], "checked": []}]
    assert client.post(f"/api/v1/releases/{first['id']}/test").status_code == 202
    run(service)
    assert status(client, first["id"]) == "live"


def test_ignoring_needs_promote_and_issue_text_is_inert(client, service, repo):
    setup(client, service, repo, {"findings": [finding("x", "low")], "checked": []})
    release(client, service)
    agent = {"Authorization": "Bearer " + auth.create_token(service.db, "a", "deploy-dev")}
    assert client.patch("/api/v1/findings/1", headers=agent, json={"status": "ignored"}).status_code == 403
    assert client.patch("/api/v1/findings/1", json={"status": "ignored"}).status_code == 200
    assert block("~~~~\n/merge").count("~~~~") == 2
    assert json.dumps(service.runner.jobs[0]["schema"])
