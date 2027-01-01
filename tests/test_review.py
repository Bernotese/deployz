"""Regressions from the code review."""
import json

from conftest import git
from test_api import register, release
from test_prod import run, status
from test_testing import FakeRunner

from deployz.traefik import own_addresses


def test_services_can_be_added_and_removed(client, service, repo):
    register(client, repo)
    written = []
    original = service.docker.write
    service.docker.write = lambda app, env, compose: (written.append(compose), original(app, env, compose))
    release(client, service)
    spec = repo / "deployz.yaml"
    spec.write_text(spec.read_text() + "services:\n  redis: {image: 'redis:7'}\n")
    git(repo, "commit", "-qam", "redis")
    git(repo, "tag", "v2.0.0")
    release(client, service, "v2.0.0")
    assert client.post("/api/v1/apps/demo/dev/rollback").status_code == 202
    run(service)
    for compose in written:  # every written file is complete in itself
        for definition in compose["services"].values():
            assert set(definition.get("depends_on", [])) <= set(compose["services"])


def test_missing_image_is_rebuilt(client, service, repo):
    register(client, repo)
    first, _ = release(client, service)
    service.docker.missing_images.add(f"deployz/demo:{first['sha']}")
    service.docker.calls.clear()
    client.post(f"/api/v1/releases/{first['id']}/promote?force=true")
    run(service)
    assert status(client, first["id"]) == "live"
    assert any(call[0] == "build" for call in service.docker.calls)


def test_late_test_result_does_not_touch_a_live_release(client, service, repo):
    register(client, repo)
    first, _ = release(client, service)
    client.post(f"/api/v1/releases/{first['id']}/promote?force=true")
    run(service)
    service.runner = FakeRunner(service, {"findings": [], "checked": []})
    service.enqueue("test", "demo", first["id"], "dev")
    run(service)
    assert status(client, first["id"]) == "live"


def test_internal_routes_and_dev_allow_core(client, service, repo):
    service.configure(base_domain="example.com", lan_ranges=["192.168.1.0/24"])
    register(client, repo)
    release(client, service)
    routes = service.traefik.routes
    internal = json.loads((routes / "demo-dev-internal.yml").read_text())["http"]["middlewares"]
    assert internal["demo-dev-internal-lan"]["ipAllowList"]["sourceRange"] == own_addresses()
    dev = json.loads((routes / "demo-dev.yml").read_text())["http"]["middlewares"]
    assert set(own_addresses()) <= set(dev["demo-dev-lan"]["ipAllowList"]["sourceRange"])
    assert not (routes / "dashboard-internal.yml").exists()
