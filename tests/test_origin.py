"""Origin decides: rc tags and branches only reach DEV, final tags on main are PROD candidates."""
import sqlite3

from conftest import git
from test_api import register, release
from test_prod import commit, run
from test_testing import FakeRunner

from deployz.db import DB


def get(client, release_id):
    return client.get(f"/api/v1/releases/{release_id}").json()


def releases(client):
    return {r["ref"]: r for r in client.get("/api/v1/apps/demo/releases").json()}


def auto(client, service, repo, runs=5):
    register(client, repo)
    client.patch("/api/v1/apps/demo", json={"promotion": "auto"})
    service.forge_for = lambda url: None
    service.runner = FakeRunner(service, *[{"findings": [], "checked": []} for _ in range(runs)])


def test_new_apps_wait_for_approval(client, service, repo):
    register(client, repo)
    assert client.get("/api/v1/apps/demo").json()["promotion"] == "approval"
    service.forge_for = lambda url: None
    service.runner = FakeRunner(service, {"findings": [], "checked": []})
    first, _ = release(client, service)
    assert get(client, first["id"])["status"] == "ready" and get(client, first["id"])["dev_only"] is None
    assert service.deployment("demo", "prod") is None
    assert client.post(f"/api/v1/releases/{first['id']}/promote").status_code == 202


def test_rc_and_branches_never_reach_prod(client, service, repo):
    auto(client, service, repo)
    git(repo, "checkout", "-qb", "work")
    commit(repo, "v1.1.0-rc.1")
    rc, _ = release(client, service, "v1.1.0-rc.1")
    result = get(client, rc["id"])
    assert result["status"] == "ready" and "kein finaler" in result["dev_only"]
    for suffix in ("", "?force=true"):
        assert client.post(f"/api/v1/releases/{rc['id']}/promote{suffix}").status_code == 409
    git(repo, "commit", "-qm", "wip", "--allow-empty")
    branch, _ = release(client, service, "work")
    assert client.post(f"/api/v1/releases/{branch['id']}/promote?force=true").status_code == 409
    assert service.deployment("demo", "prod") is None
    # Even a job queued by other means does not bring it to PROD.
    job = service.enqueue("promote", "demo", rc["id"], "prod")
    run(service)
    assert service.db.one("SELECT status FROM job WHERE id=?", job)["status"] == "failed"
    assert service.deployment("demo", "prod") is None


def test_final_tag_counts_only_on_main(client, service, repo):
    auto(client, service, repo)
    git(repo, "checkout", "-qb", "work")
    commit(repo, "v2.0.0")
    side, _ = release(client, service, "v2.0.0")
    assert "nicht auf main" in get(client, side["id"])["dev_only"]
    assert client.post(f"/api/v1/releases/{side['id']}/promote?force=true").status_code == 409

    git(repo, "checkout", "-q", "main")
    git(repo, "merge", "-q", "--ff-only", "work")
    again, created = release(client, service, "v2.0.0")  # the same release, checked again
    assert again["id"] == side["id"] and created["created_new"]
    result = get(client, side["id"])
    assert result["status"] == "live" and result["dev_only"] is None


def test_rc_then_final_on_the_same_commit(client, service, repo):
    auto(client, service, repo)
    commit(repo, "v1.1.0-rc.1")
    rc, _ = release(client, service, "v1.1.0-rc.1")
    git(repo, "tag", "v1.1.0")
    final, _ = release(client, service, "v1.1.0")
    result = get(client, rc["id"])
    assert final["id"] == rc["id"] and result["ref"] == "v1.1.0" and result["status"] == "live"
    # A later call with the rc tag does not turn it back into a DEV release.
    release(client, service, "v1.1.0-rc.1")
    assert get(client, rc["id"])["ref"] == "v1.1.0"


def test_final_tag_is_not_lost_while_rc_is_in_the_queue(client, service, repo):
    auto(client, service, repo)
    commit(repo, "v1.1.0-rc.1")
    first = client.post("/api/v1/releases", json={"app": "demo", "ref": "v1.1.0-rc.1"}).json()
    git(repo, "tag", "v1.1.0")
    client.post("/api/v1/releases", json={"app": "demo", "ref": "v1.1.0"})
    run(service)
    assert get(client, first["id"])["status"] == "live"
    assert len(service.db.all("SELECT 1 FROM job WHERE kind='test'")) == 1


def test_poller_releases_rc_and_final_and_final_is_tested_first(client, service, repo):
    auto(client, service, repo)
    service.poll_tags()
    commit(repo, "v1.1.0")
    git(repo, "checkout", "-qb", "work")
    commit(repo, "v1.2.0-rc.1")
    commit(repo, "v1.2.0-rc.2")
    git(repo, "checkout", "-q", "main")
    service.poll_tags()
    run(service)
    found = releases(client)
    assert set(found) == {"v1.1.0", "v1.2.0-rc.2"}
    assert found["v1.1.0"]["status"] == "live" and found["v1.2.0-rc.2"]["status"] == "ready"
    assert service.deployment("demo", "dev")["release_id"] == found["v1.2.0-rc.2"]["id"]


def test_update_does_not_release_old_rc_tags(client, service, repo):
    register(client, repo)
    commit(repo, "v1.1.0-rc.1")
    service.db.set_setting("tags:demo", ["v1.0.0"])  # as stored by 0.3.0
    service.poll_tags()
    assert releases(client) == {}


def test_rollback_to_an_earlier_prod_version_still_works(client, service, repo):
    auto(client, service, repo)
    first, _ = release(client, service)
    commit(repo, "v2.0.0")
    release(client, service, "v2.0.0")
    assert client.post("/api/v1/apps/demo/prod/rollback").status_code == 202
    run(service)
    assert service.deployment("demo", "prod")["release_id"] == first["id"]


def test_upgrade_keeps_only_prod_releases_promotable(tmp_path):
    path = tmp_path / "old.db"
    old = sqlite3.connect(path)
    old.executescript(
        "CREATE TABLE release (id INTEGER PRIMARY KEY, app TEXT, ref TEXT, sha TEXT, status TEXT, error TEXT, "
        "subject TEXT, spec TEXT, created TEXT);"
        "CREATE TABLE history (id INTEGER PRIMARY KEY, app TEXT, env TEXT, release_id INTEGER, spec TEXT, at TEXT);"
        "INSERT INTO release (id, status) VALUES (1, 'superseded'), (2, 'ready');"
        "INSERT INTO history (env, release_id) VALUES ('prod', 1), ('dev', 2);")
    old.commit()
    old.close()
    DB(path)
    rows = DB(path).all("SELECT dev_only FROM release ORDER BY id")
    assert rows[0]["dev_only"] is None and rows[1]["dev_only"]
