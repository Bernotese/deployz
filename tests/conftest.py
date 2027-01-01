import shutil
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from deployz import auth
from deployz.api import create_app
from deployz.docker import Docker
from deployz.errors import DeployzError
from deployz.service import Service

ROOT = Path(__file__).resolve().parents[1]


class FakeDocker(Docker):
    """Real Compose logic, but no Docker calls."""

    def __init__(self, data_dir):
        super().__init__(data_dir)
        self.missing_images = set()
        self.calls, self.fail_health, self.log_text = [], False, "web | token=s3cr3t-value"

    def _run(self, args, timeout=900):
        self.calls.append(args)
        return self.log_text if "logs" in args else ""

    def wait_healthy(self, app, env, slot, *args):
        restarted = self.calls and self.calls[-1][-2:] == ["start", f"web-{slot}"]
        if self.fail_health and not restarted:
            raise DeployzError("Healthcheck fehlgeschlagen")

    def image_exists(self, image):
        return image not in self.missing_images

    def inspect(self, name):
        return {"running": True, "restarts": 0, "oom": False}

    def backup(self, app, env, target):
        target.mkdir(parents=True)
        return ["web0"]

    def web(self, app, env):
        services = self.read(app, env)["services"]
        return next(v for k, v in services.items() if k.startswith("web-"))


def git(repo, *args):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=repo, check=True,
                   capture_output=True)


@pytest.fixture
def repo(tmp_path):
    path = tmp_path / "repo"
    shutil.copytree(ROOT / "examples" / "demo-app", path)
    git(path, "init", "-q", "-b", "main")
    git(path, "add", "-A")
    git(path, "commit", "-qm", "one")
    git(path, "tag", "-a", "v1.0.0", "-m", "v1")
    return path


@pytest.fixture
def service(tmp_path):
    return Service(tmp_path / "data", allow_local_repos=True, docker=FakeDocker(tmp_path / "data"),
                   switch_delay=0)


@pytest.fixture
def client(service):
    with TestClient(create_app(service, worker=False)) as client:
        client.headers["Authorization"] = "Bearer " + auth.create_token(service.db, "admin", "admin")
        yield client
