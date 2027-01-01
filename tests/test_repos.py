"""Rules for repositories and pull requests. The whole flow with real Git is in acceptance_agent.sh."""
import pytest
from test_api import register

from deployz.auth import Actor
from deployz.errors import DeployzError
from deployz.forge import Forgejo, GitLab
from deployz.service import SYSTEM

SHA = "a" * 40
AGENT = Actor("agent", "deploy-dev", "demo")


class FakeForgejo(Forgejo):
    def __init__(self, names=()):
        super().__init__("https://git.apps.test", "t", "http://forgejo:3000")
        self.names, self.merged, self.busy = list(names), [], 0
        self.pull = {"number": 1, "state": "open", "sha": SHA, "conflicts": False,
                     "check": {"state": "success", "text": "ok"}}

    def _repo_names(self, org):
        return self.names

    def ensure_repo(self, org, name):
        new = name not in self.names
        self.names.append(name)
        return new

    def show_pull(self, project, number):
        return self.pull

    def create_pull(self, project, branch, title, text):
        return {"number": 1}

    def merge_pull(self, project, number, sha):
        if self.busy:
            self.busy -= 1
            raise DeployzError("Forgejo antwortet mit 405.")
        self.merged.append((project, number, sha))


class FakeGit:
    def __init__(self, refs):
        self.refs = refs.__getitem__

    def check_url(self, url):
        pass


@pytest.fixture
def forge(service):
    found = FakeForgejo()
    service.configure(base_domain="apps.test")
    service.forges = lambda: [found]
    return found


def test_new_repo_is_registered_and_nothing_counts_as_old(service, forge):
    done = service.setup_repo(SYSTEM, "demo")
    assert done["created"] and done["clone_url"] == "http://deployz.apps.test/git/demo.git"
    assert service._app("demo")["repo_url"] == "https://git.apps.test/apps/demo.git"
    assert service.db.setting("pullset:demo") == [] and service.db.setting("tagset:demo") == []
    with pytest.raises(DeployzError, match="Rolle"):
        service.setup_repo(AGENT, "demo")


def test_existing_app_moves_only_after_its_repo_was_migrated(service, forge):
    service.register_app(SYSTEM, "demo", "https://gitlab.example.com/a/demo.git")
    service.db.set_setting("tagset:demo", ["v1.0.0"])
    with pytest.raises(DeployzError, match="kein Zugang eingerichtet"):
        service.setup_repo(SYSTEM, "demo")
    assert forge.names == []
    forge.names.append("demo")
    refs = {"https://gitlab.example.com/a/demo.git": {"refs/heads/main": SHA, "refs/tags/v1.0.0": SHA},
            "https://git.apps.test/apps/demo.git": {"refs/heads/main": SHA}}
    service.git = lambda: FakeGit(refs)
    with pytest.raises(DeployzError, match="nicht auf dem Stand"):
        service.setup_repo(SYSTEM, "demo")
    assert "gitlab" in service._app("demo")["repo_url"]
    refs["https://git.apps.test/apps/demo.git"]["refs/tags/v1.0.0"] = SHA
    assert service.apps_elsewhere() == ["demo"]
    assert service.setup_repo(SYSTEM, "demo")["created"] is False
    assert service._app("demo")["repo_url"] == "https://git.apps.test/apps/demo.git"
    assert service.db.setting("tagset:demo") == ["v1.0.0"]  # old tags trigger nothing


def test_merge_needs_the_seen_state_and_a_green_check(service, forge):
    service.setup_repo(SYSTEM, "demo")
    for change, sha, text in (({}, "b" * 40, "anderen Stand"), ({"check": None}, SHA, "nicht grün"),
                              ({"check": {"state": "pending", "text": "läuft"}}, SHA, "nicht grün"),
                              ({"conflicts": True}, SHA, "Konflikte"), ({"state": "merged"}, SHA, "nicht offen")):
        good = dict(forge.pull)
        forge.pull.update(change)
        with pytest.raises(DeployzError, match=text):
            service.merge_pull(AGENT, "demo", 1, sha)
        forge.pull = good
    for actor in (Actor("r", "read"), Actor("x", "deploy-dev", "andere")):
        with pytest.raises(DeployzError):
            service.merge_pull(actor, "demo", 1, SHA)
    assert forge.merged == []
    forge.busy = 1
    service.merge_pull(AGENT, "demo", 1, SHA)
    assert forge.merged == [("apps/demo", 1, SHA)]


def test_gitlab_apps_get_a_clear_answer(service):
    service.register_app(SYSTEM, "demo", "https://gitlab.example.com/a/demo.git")
    service.forges = lambda: [GitLab("https://gitlab.example.com", "t")]
    with pytest.raises(DeployzError, match="nur mit Forgejo"):
        service.list_pulls(SYSTEM, "demo")


def test_git_address_asks_for_credentials(client, service, repo):
    register(client, repo)
    path = "/git/demo.git/info/refs?service=git-upload-pack"
    client.headers.pop("Authorization")
    answer = client.get(path)
    assert answer.status_code == 401 and answer.headers["www-authenticate"].startswith("Basic")
    assert client.get(path, headers={"Authorization": "Basic %%%"}).status_code == 401
    assert client.post("/git/demo.git/etwas").status_code == 403
