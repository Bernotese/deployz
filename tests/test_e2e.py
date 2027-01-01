"""Real Docker daemon: register the demo app, deploy it to DEV via API, failure case, cleanup."""
import os
import shutil
import subprocess
import urllib.request

import pytest
from fastapi.testclient import TestClient

from deployz import auth
from deployz.api import create_app
from deployz.service import Service

pytestmark = [pytest.mark.docker, pytest.mark.skipif(not shutil.which("docker"), reason="kein Docker")]


def test_demo_app_runs_on_dev(tmp_path, repo):
    service = Service(tmp_path / "data", allow_local_repos=True, health_timeout=20)
    name = "demo"
    with TestClient(create_app(service, worker=False)) as client:
        client.headers["Authorization"] = "Bearer " + auth.create_token(service.db, "admin", "admin")
        app = client.post("/api/v1/apps", json={"name": name, "repo_url": repo.as_uri()}).json()

        def release(ref):
            created = client.post("/api/v1/releases", json={"app": name, "ref": ref}).json()
            while service.run_next_job():
                pass
            return client.get(f"/api/v1/jobs/{created['job_id']}").json()

        try:
            job = release("v1.0.0")
            assert job["status"] == "succeeded", job
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            page = opener.open(f"http://127.0.0.1:{app['dev_port']}/", timeout=5).read().decode()
            assert "Buy milk" in page and "v1.0.0" in page
            assert client.post(f"/api/v1/apps/{name}/dev/stop").status_code == 200
            assert client.post(f"/api/v1/apps/{name}/dev/restart").status_code == 200

            client.put(f"/api/v1/apps/{name}/dev/secrets", json={"name": "DEMO_BUGS", "value": "unhealthy"})
            subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "two",
                            "--allow-empty"], cwd=repo, check=True)
            job = release("main")
            assert job["status"] == "failed" and "Healthcheck" in job["error"], job
            assert "GET /health" in job["log"]  # logs of the broken version
            assert "v1.0.0" in opener.open(f"http://127.0.0.1:{app['dev_port']}/", timeout=5).read().decode()
        finally:
            assert client.delete(f"/api/v1/apps/{name}?confirm={name}").status_code == 204
