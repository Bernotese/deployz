import json

import pytest
from conftest import git
from test_api import register, release

from deployz.cloudflare import Cloudflare
from deployz.errors import DeployzError


def run(service):
    while service.run_next_job():
        pass


def commit(repo, tag):
    git(repo, "commit", "-qm", tag, "--allow-empty")
    git(repo, "tag", tag)


def status(client, release_id):
    return client.get(f"/api/v1/releases/{release_id}").json()["status"]


def promote(client, service, release_id):
    response = client.post(f"/api/v1/releases/{release_id}/promote?force=true")
    assert response.status_code == 202, response.text
    run(service)


def live_version(service):
    return service.docker.web("demo", "prod")["environment"]["APP_VERSION"]


def test_broken_release_leaves_prod_untouched(client, service, repo):
    register(client, repo)
    first, _ = release(client, service)
    promote(client, service, first["id"])
    assert status(client, first["id"]) == "live"
    before = service.docker.read("demo", "prod")

    commit(repo, "v2.0.0")
    second, _ = release(client, service, "v2.0.0")
    service.docker.fail_health = True
    promote(client, service, second["id"])
    assert status(client, second["id"]) == "rolled_back"
    assert service.docker.read("demo", "prod") == before
    assert service.deployment("demo", "prod")["release_id"] == first["id"]


def test_update_switches_slot_backs_up_and_rolls_back(client, service, repo):
    register(client, repo)
    first, _ = release(client, service)
    promote(client, service, first["id"])
    commit(repo, "v2.0.0")
    second, _ = release(client, service, "v2.0.0")
    promote(client, service, second["id"])
    assert live_version(service) == "v2.0.0"
    assert service.deployment("demo", "prod")["slot"] == "green"
    assert status(client, first["id"]) == "superseded"
    assert list((service.data_dir / "backups" / "demo" / "prod").iterdir())

    assert client.post("/api/v1/apps/demo/prod/rollback").status_code == 202
    run(service)
    assert live_version(service) == "v1.0.0"
    assert (status(client, first["id"]), status(client, second["id"])) == ("live", "rolled_back")
    # No return to a version that was rolled back.
    assert client.post("/api/v1/apps/demo/prod/rollback").status_code == 409


def test_domain_writes_routes_and_uses_no_host_ports(client, service, repo):
    service.configure(base_domain="example.com", tls="production", acme_email="a@example.com")
    register(client, repo)
    first, _ = release(client, service)
    promote(client, service, first["id"])
    assert "ports" not in service.docker.web("demo", "prod")
    prod = json.loads((service.traefik.routes / "demo-prod.yml").read_text())["http"]
    dev = json.loads((service.traefik.routes / "demo-dev.yml").read_text())["http"]
    assert prod["routers"]["demo-prod"]["rule"] == "Host(`demo.example.com`)"
    assert "middlewares" not in prod and "middlewares" in dev
    assert prod["services"]["demo-prod"]["loadBalancer"]["servers"][0]["url"] == "http://dz-demo-prod-blue:8000"
    static = json.loads((service.traefik.dir / "traefik.yml").read_text())
    assert static["certificatesResolvers"]["le"]["acme"]["dnsChallenge"]["provider"] == "cloudflare"
    assert static["certificatesResolvers"]["le"]["acme"]["dnsChallenge"]["propagation"]["disableChecks"] is True
    assert client.get("/api/v1/apps/demo").json()["urls"]["prod"] == "https://demo.example.com"


def test_name_with_existing_dns_record_is_rejected(client, service, repo, monkeypatch):
    monkeypatch.setattr(Cloudflare, "name_taken", lambda self, host: host.startswith("gitlab."))
    service.configure(base_domain="example.com", cloudflare_token="t")
    assert register(client, repo, "gitlab").status_code == 409
    assert register(client, repo, "demo").status_code == 201


@pytest.mark.parametrize("settings", [{"base_domain": "x`) || Host(`y.com"}, {"tls": "maybe"},
                                      {"lan_ranges": ["not-a-net"]}])
def test_rejects_bad_settings(service, settings):
    with pytest.raises(DeployzError):
        service.configure(**settings)
