"""App checks, pull requests and commit status (without a real server; see test_forgejo.py for that)."""
import sqlite3
import subprocess

import pytest
from conftest import git
from test_api import register, release
from test_prod import run

from deployz.db import DB
from deployz.errors import DeployzError
from deployz.service import SYSTEM


class FakeForge:
    kind = "forgejo"

    def __init__(self):
        self.open, self.statuses, self.fail = [], [], False

    def project(self, url):
        return "bot/demo"

    def pulls(self, project):
        return self.open

    def set_status(self, project, sha, state, text, url):
        if self.fail:
            raise DeployzError("weg")
        self.statuses.append((sha, state))

    def create_issue(self, *args):
        return {"number": 1, "url": "https://git/1"}


def head(repo):
    return subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True).stdout.strip()


def push(repo, forge, message):
    git(repo, "commit", "-qm", message, "--allow-empty")
    forge.open = [{"number": 7, "branch": "work", "sha": head(repo)}]
    return head(repo)


@pytest.fixture
def forge(client, service, repo):
    found = FakeForge()
    service.forge_for = lambda url: found
    register(client, repo)
    return found


def test_new_pull_request_states_go_to_dev_only(client, service, repo, forge):
    git(repo, "checkout", "-qb", "work")
    push(repo, forge, "alt")
    service.poll_pulls(SYSTEM)
    assert client.get("/api/v1/apps/demo/releases").json() == []  # existing ones on the first run
    sha = push(repo, forge, "neu")
    service.poll_pulls(SYSTEM)
    service.poll_pulls(SYSTEM)
    service.report_statuses()
    run(service)
    service.report_statuses()
    service.report_statuses()
    found = client.get("/api/v1/apps/demo/releases").json()
    assert [(r["ref"], r["sha"], r["status"]) for r in found] == [("work", sha, "testing")]
    assert found[0]["dev_only"] and service.deployment("demo", "prod") is None
    assert forge.statuses == [(sha, "pending"), (sha, "success")]  # without a runner DEV counts


def test_first_pull_request_after_a_failed_first_poll_is_deployed(client, service, repo, forge):
    working, forge.pulls = forge.pulls, lambda project: (_ for _ in ()).throw(DeployzError("404"))
    service.poll_pulls(SYSTEM)  # repository still empty
    forge.pulls = working
    git(repo, "checkout", "-qb", "work")
    sha = push(repo, forge, "erster")
    service.poll_pulls(SYSTEM)
    assert [r["sha"] for r in client.get("/api/v1/apps/demo/releases").json()] == [sha]


def test_broken_pull_request_does_not_block_others(client, service, repo, forge):
    service.poll_pulls(SYSTEM)
    git(repo, "checkout", "-qb", "work")
    sha = push(repo, forge, "gut")
    forge.open.insert(0, {"number": 6, "branch": "weg", "sha": "0" * 40})
    original = service.create_release

    def create(actor, app, ref, label=None):
        if ref == "0" * 40:
            raise DeployzError("nicht gefunden")
        return original(actor, app, ref, label=label)

    service.create_release = create
    service.poll_pulls(SYSTEM)
    assert [r["sha"] for r in client.get("/api/v1/apps/demo/releases").json()] == [sha]
    assert service.db.setting("pullset:demo") == [sha]  # the broken one is retried


def test_outdated_queued_state_is_skipped(client, service, repo, forge):
    git(repo, "checkout", "-qb", "work")
    service.poll_pulls(SYSTEM)
    old = push(repo, forge, "eins")
    service.poll_pulls(SYSTEM)
    new = push(repo, forge, "zwei")
    service.poll_pulls(SYSTEM)
    run(service)
    states = {r["sha"]: r["status"] for r in client.get("/api/v1/apps/demo/releases").json()}
    assert states == {old: "failed", new: "testing"}


def test_steps_in_between_are_reported_once(client, service, repo, forge):
    first, _ = release(client, service)
    for status in ("queued", "building", "dev_deploy", "ready", "live"):
        service.db.run("UPDATE release SET status=? WHERE id=?", status, first["id"])
        service.report_statuses()
    assert [state for _, state in forge.statuses] == ["pending", "success"]


def test_aborted_agent_test_is_red_until_it_is_repeated(client, service, repo, forge):
    first, _ = release(client, service)
    service.runner = object()
    service.db.run("UPDATE release SET error='Runner nicht angemeldet' WHERE id=?", first["id"])
    service.report_statuses()
    service.db.run("UPDATE release SET error=NULL, status='ready' WHERE id=?", first["id"])
    service.report_statuses()
    assert [state for _, state in forge.statuses] == ["failure", "success"]


def test_failing_app_tests_stop_before_dev(client, service, repo, forge):
    spec = repo / "deployz.yaml"
    spec.write_text(spec.read_text() + "checks: {run: 'python -m unittest', target: test}\n")
    git(repo, "commit", "-qam", "checks")
    original = service.docker._run

    def failing(args, timeout=900):
        if args[0] == "run" and "python -m unittest" in args:
            assert args[args.index("--network") + 1] == "none"
            raise DeployzError("1 failed")
        return original(args, timeout)

    service.docker._run = failing
    result, _ = release(client, service, "main")
    assert result["status"] == "failed" and "Tests der App fehlgeschlagen" in result["error"]
    assert service.deployment("demo", "dev") is None
    service.report_statuses()
    assert forge.statuses[-1][1] == "failure"


def test_status_is_retried_but_not_forever(client, service, repo, forge):
    release(client, service)
    forge.fail = True
    for _ in range(3):
        service.report_statuses()
    forge.fail = False
    service.report_statuses()
    assert len(forge.statuses) == 1


def test_upgrade_does_not_report_old_releases(tmp_path):
    path = tmp_path / "old.db"
    old = sqlite3.connect(path)
    old.executescript("CREATE TABLE release (id INTEGER PRIMARY KEY, app TEXT, ref TEXT, sha TEXT, status TEXT, "
                      "error TEXT, subject TEXT, spec TEXT, dev_only TEXT, created TEXT);"
                      "INSERT INTO release (id, status) VALUES (1, 'ready');")
    old.commit()
    old.close()
    assert DB(path).one("SELECT reported FROM release")["reported"] == "skip"
