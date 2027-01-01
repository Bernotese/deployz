"""Installation settings from the environment."""
import json
import os
import subprocess
import sys

CODE = """
import json
from deployz import config
from deployz.bundled import BundledForgejo
print(json.dumps([config.DASHBOARD_HOST, config.GIT_HOST, config.PROD_BRANCH, list(config.APP_PORTS)[:2],
                  len(config.APP_PORTS), config.DNS_DELAY, sorted(config.RESERVED)]))
"""


def load(**env):
    clean = {k: v for k, v in os.environ.items() if not k.startswith("DEPLOYZ_")}
    return subprocess.run([sys.executable, "-c", CODE], env={**clean, **env}, capture_output=True, text=True)


def test_defaults_also_for_empty_values():
    for env in ({}, {"DEPLOYZ_GIT_HOST": "", "DEPLOYZ_APP_PORTS": "", "DEPLOYZ_DNS_DELAY": ""}):
        assert json.loads(load(**env).stdout) == ["deployz", "git", "main", [20000, 20001], 1000, 60,
                                                  ["deployz", "git"]]


def test_custom_values():
    done = load(DEPLOYZ_DASHBOARD_HOST="ops", DEPLOYZ_GIT_HOST="code", DEPLOYZ_PROD_BRANCH="release/stable",
                DEPLOYZ_APP_PORTS="31000-31099", DEPLOYZ_DNS_DELAY="0")
    assert json.loads(done.stdout) == ["ops", "code", "release/stable", [31000, 31001], 100, 0,
                                       ["code", "deployz", "git", "ops"]]


def test_invalid_values_stop_with_the_name_of_the_setting():
    for name, value in (("DEPLOYZ_GIT_HOST", "a.b"), ("DEPLOYZ_APP_PORTS", "80-90"), ("DEPLOYZ_DNS_DELAY", "soon"),
                        ("DEPLOYZ_APP_PORTS", "30000-20000"), ("DEPLOYZ_PROD_BRANCH", "--upload-pack=x"),
                        ("DEPLOYZ_DASHBOARD_HOST", "git")):
        done = load(**{name: value})
        assert done.returncode and name in done.stderr, (name, done.stderr)


def test_host_names_are_used_everywhere(client, service, repo, monkeypatch):
    from deployz import config
    from test_api import register

    monkeypatch.setattr(config, "DASHBOARD_HOST", "ops")
    service.configure(base_domain="apps.test", tls="off")
    register(client, repo)
    assert "ops.apps.test" in (service.traefik.routes / "dashboard.yml").read_text()
    assert service.clone_url("demo") == "http://ops.apps.test/git/demo.git"
    assert "deployz.apps.test" not in client.get("/api/v1/status/apps").text
