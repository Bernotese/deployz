import json

from test_api import register, release
from test_prod import commit, promote, run
from test_testing import FakeGitLab

LOG = "web-blue-1  | 2026-12-30T10:00:0{}Z ERROR unhandled exception in /add: id {}"


def live(client, service, repo):
    gitlab = FakeGitLab()
    service.forge_for = lambda url: gitlab
    register(client, repo)
    first, _ = release(client, service)
    promote(client, service, first["id"])
    service.docker.log_text = ""
    return gitlab, first


def test_same_prod_error_gives_exactly_one_issue(client, service, repo):
    gitlab, _ = live(client, service, repo)
    service.watch_once()
    assert gitlab.issues == []
    for n in (1, 2):
        service.docker.log_text = LOG.format(n, n)
        with open(service.traefik.dir / "access.log", "a") as handle:
            handle.write(json.dumps({"RouterName": "demo-prod@file", "DownstreamStatus": 500,
                                     "RequestMethod": "POST", "RequestPath": "/add"}) + "\n")
        service.watch_once()
    assert len(gitlab.issues) == 1, gitlab.issues
    finding = client.get("/api/v1/findings").json()[0]
    assert finding["count"] == 2 and "POST /add" in finding["evidence"]


def test_outage_right_after_release_rolls_back_once(client, service, repo):
    gitlab, first = live(client, service, repo)
    commit(repo, "v2.0.0")
    second, _ = release(client, service, "v2.0.0")
    promote(client, service, second["id"])
    service.docker.fail_health = True
    service.watch_once()
    assert client.get("/api/v1/findings").json() == []  # a single failure is not enough
    def bad_gateway():
        with open(service.traefik.dir / "access.log", "a") as handle:
            for _ in range(5):
                handle.write(json.dumps({"RouterName": "demo-prod@file", "DownstreamStatus": 502}) + "\n")

    bad_gateway()
    service.watch_once()
    bad_gateway()
    service.docker.fail_health = False
    run(service)
    assert client.get(f"/api/v1/releases/{second['id']}").json()["status"] == "rolled_back"
    assert service.deployment("demo", "prod")["release_id"] == first["id"]
    assert gitlab.issues == ["[deployz] PROD ist nicht erreichbar"]
    service.watch_once()
    assert gitlab.states == [(1, "close")]
