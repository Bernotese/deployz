"""All Docker calls. Compose files are JSON (valid YAML)."""
import json
import os
import subprocess
import time
import uuid
from pathlib import Path

from .config import PROD_BRANCH
from .errors import DeployzError
from .spec import Checks, Resources, Spec

PROBE_IMAGE = "curlimages/curl:8.11.1"
BACKUP_IMAGE = "alpine:3.21"
FORGEJO_CONTAINER = "deployz-forgejo"
CORE_CONTAINER = "deployz-core"
FORGEJO_IMAGE = "codeberg.org/forgejo/forgejo:15"  # LTS


def project(app: str, env: str) -> str:
    return f"dz-{app}-{env}"


def container(app: str, env: str, slot: str) -> str:
    return f"{project(app, env)}-{slot}"


def compose_file(spec: Spec, app: str, env: str, slot: str, image: str, secrets: dict[str, str],
                 port: int | None, version: str, bind: str = "127.0.0.1") -> dict:
    """One web service per slot (blue/green) plus the permanent services. port only without a domain."""
    def variables(names):
        # Double "$", otherwise Compose replaces parts of secrets with its own variables.
        return {n: secrets[n].replace("$", "$$") for n in names if n in secrets}

    volumes: dict = {}

    def volume(name, path):
        volumes[name] = {}
        return f"{name}:{path}"

    web = {
        "image": image,
        "container_name": container(app, env, slot),
        "restart": "unless-stopped",
        "environment": {"APP_VERSION": version.replace("$", "$$"), **variables([*spec.env, *spec.secrets])},
        "volumes": [volume(f"web{i}", p) for i, p in enumerate(spec.volumes)],
        "mem_limit": spec.resources.memory,
        "cpus": spec.resources.cpus,
        "security_opt": ["no-new-privileges:true"],
    }
    if port:
        web["ports"] = [f"{bind}:{port}:{spec.web.port}"]
    if spec.services:
        web["depends_on"] = sorted(spec.services)
    services = {f"web-{slot}": web}
    for name, service in spec.services.items():
        services[name] = {
            "image": service.image,
            "restart": "unless-stopped",
            "environment": variables(service.env),
            "volumes": [volume(f"svc-{name}", service.volume)] if service.volume else [],
            "mem_limit": spec.resources.memory,
            "security_opt": ["no-new-privileges:true"],
        }
    return {"name": project(app, env), "services": services, "volumes": volumes}


class Docker:
    def __init__(self, data_dir: Path, proxy_container: str = "deployz-traefik"):
        self.stacks = data_dir / "stacks"
        self.proxy = proxy_container
        self.git_file = data_dir / "forgejo.json"
        self.git_project = os.getenv("DEPLOYZ_GIT_PROJECT") or "deployz-git"

    def _run(self, args: list[str], timeout: int = 900) -> str:
        try:
            done = subprocess.run(["docker", *args], capture_output=True, text=True, timeout=timeout,
                                  errors="replace")
        except subprocess.TimeoutExpired as error:
            raise DeployzError(f"docker {args[0]} hat zu lange gedauert.", status=502) from error
        if done.returncode:
            raise DeployzError(f"docker {args[0]} fehlgeschlagen: {(done.stderr or done.stdout).strip()[-2000:]}",
                               status=502)
        return done.stdout + done.stderr

    def build(self, context: Path, image: str) -> str:
        return self._run(["build", "--tag", image, str(context)], timeout=1800)

    def check(self, context: Path, image: str, checks: Checks, resources: Resources) -> str:
        """The app's own tests in a throwaway container. Raises DeployzError if they fail."""
        temporary = f"{image}-checks" if checks.target else None
        if temporary:
            self._run(["build", "--target", checks.target, "--tag", temporary, str(context)], timeout=1800)
        name = f"dz-check-{uuid.uuid4().hex[:12]}"
        try:
            return self._run(["run", "--rm", "--name", name, "--network", "none", "--memory", resources.memory,
                              "--cpus", str(resources.cpus), "--pids-limit", "512", "--security-opt",
                              "no-new-privileges:true", "--entrypoint", "sh", temporary or image, "-c", checks.run],
                             timeout=checks.timeout)
        except DeployzError as error:
            raise DeployzError(f"Tests der App fehlgeschlagen: {error.message}",
                               "Lokal mit demselben Befehl im Image nachstellen.", 422) from error
        finally:
            try:  # after a timeout the container would keep running
                self._run(["rm", "--force", name], timeout=60)
            except DeployzError:
                pass
            if temporary:
                self.remove_image(temporary)

    def image_exists(self, image: str) -> bool:
        try:
            self._run(["image", "inspect", "--format", "{{.Id}}", image], timeout=60)
            return True
        except DeployzError:
            return False

    def _file(self, app: str, env: str) -> Path:
        return self.stacks / f"{project(app, env)}.json"

    def read(self, app: str, env: str) -> dict | None:
        file = self._file(app, env)
        return json.loads(file.read_text()) if file.exists() else None

    def write(self, app: str, env: str, compose: dict):
        self.stacks.mkdir(exist_ok=True)
        fd = os.open(self._file(app, env), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as handle:
            json.dump(compose, handle, indent=1)

    def compose(self, app: str, env: str, *args: str) -> str:
        if not self._file(app, env).exists():
            raise DeployzError(f"'{app}' ist auf {env} nicht deployt.", "Zuerst ein Release anlegen.", 404)
        return self._run(["compose", "-p", project(app, env), "-f", str(self._file(app, env)), *args])

    # ---- Network to the proxy

    def connect_proxy(self, app: str, env: str):
        try:
            self._run(["network", "connect", f"{project(app, env)}_default", self.proxy], timeout=60)
        except DeployzError as error:
            # Already connected is fine; without a proxy container (development) there is nothing to do.
            if "already exists" not in error.message and "No such container" not in error.message:
                raise

    def disconnect_proxy(self, app: str, env: str):
        try:
            self._run(["network", "disconnect", f"{project(app, env)}_default", self.proxy], timeout=60)
        except DeployzError:
            pass

    def restart_proxy(self) -> bool:
        try:
            self._run(["restart", self.proxy], timeout=120)
            return True
        except DeployzError as error:
            if "No such container" in error.message:
                return False
            raise

    # ---- Operation

    def wait_healthy(self, app: str, env: str, slot: str, port: int, path: str, timeout: int):
        """HTTP check from a helper container, so the app image needs no curl."""
        url = f"http://{container(app, env, slot)}:{port}{path}"
        deadline = time.monotonic() + timeout
        while True:
            try:
                return self.probe(app, env, url)
            except DeployzError as error:
                last = error.message[-300:]
            if time.monotonic() >= deadline:
                raise DeployzError(f"Healthcheck {path} nach {timeout}s nicht erfolgreich: {last}",
                                   "Logs der Instanz ansehen.")
            time.sleep(1)

    def probe(self, app: str, env: str, url: str) -> None:
        self._run(["run", "--rm", "--network", f"{project(app, env)}_default", PROBE_IMAGE,
                   "--noproxy", "*", "--fail", "--silent", "--show-error", "--max-time", "3",
                   "--output", "/dev/null", url], timeout=120)

    def inspect(self, name: str) -> dict:
        data = json.loads(self._run(["inspect", "--format", "{{json .}}", name], timeout=60).splitlines()[0])
        return {"running": data["State"]["Running"], "restarts": data.get("RestartCount", 0),
                "oom": data["State"].get("OOMKilled", False)}

    def exec_web(self, app: str, env: str, slot: str, command: str) -> str:
        return self.compose(app, env, "exec", "-T", f"web-{slot}", "sh", "-c", command)

    def logs(self, app: str, env: str, lines: int, since: str | None = None) -> str:
        extra = ["--since", since] if since else []
        return self.compose(app, env, "logs", "--no-color", "--timestamps", "--tail", str(lines), *extra)

    def status(self, app: str, env: str) -> list[dict]:
        out = self.compose(app, env, "ps", "--all", "--format", "json")
        rows = [json.loads(line) for line in out.splitlines() if line.startswith("{")]
        return [{"service": r["Service"], "state": r["State"]} for r in rows]

    def backup(self, app: str, env: str, target: Path) -> list[str]:
        """Backs up all volumes as tar.gz. The containers are paused briefly."""
        volumes = list((self.read(app, env) or {}).get("volumes", {}))
        if not volumes:
            return []
        target.mkdir(parents=True, mode=0o700)
        try:
            self.compose(app, env, "pause")
        except DeployzError:
            pass  # e.g. a restarting container: back up without the pause, the fix has to get through
        try:
            for volume in volumes:
                with open(target / f"{volume}.tar.gz", "wb") as handle:
                    done = subprocess.run(
                        ["docker", "run", "--rm", "-v", f"{project(app, env)}_{volume}:/v:ro", BACKUP_IMAGE,
                         "tar", "czf", "-", "-C", "/v", "."], stdout=handle, stderr=subprocess.PIPE, timeout=1800)
                if done.returncode:
                    raise DeployzError(f"Backup von '{volume}' fehlgeschlagen: {done.stderr.decode()[-500:]}")
        finally:
            try:
                self.compose(app, env, "unpause")
            except DeployzError:
                pass  # nothing was paused
        return volumes

    def start_forgejo(self, url: str, update: bool = False):
        """Forgejo as its own Compose project: survives 'docker compose down' of deployz. No published port."""
        image = os.getenv("DEPLOYZ_FORGEJO_IMAGE") or FORGEJO_IMAGE
        prefix = "GITEA" if "gitea/" in image else "FORGEJO"
        settings = {"security__INSTALL_LOCK": "true", "server__ROOT_URL": f"{url}/", "server__DISABLE_SSH": "true",
                    "service__DISABLE_REGISTRATION": "true", "service__REQUIRE_SIGNIN_VIEW": "true",
                    "repository__DEFAULT_PRIVATE": "private", "repository__DEFAULT_BRANCH": PROD_BRANCH,
                    "actions__ENABLED": "false",  # deployz is the pipeline
                    "migrations__ALLOW_LOCALNETWORKS": "true"}  # moving from a GitLab in the LAN
        self.git_file.write_text(json.dumps({"name": self.git_project, "services": {"forgejo": {
            "image": image, "container_name": FORGEJO_CONTAINER, "restart": "unless-stopped",
            "environment": {f"{prefix}__{k}": v for k, v in settings.items()},
            "volumes": ["forgejo:/data"]}}, "volumes": {"forgejo": {}}}, indent=1))
        self._git_compose("up", "--detach", "--quiet-pull", "--pull", "always" if update else "missing")
        self.connect_forgejo()

    def _git_compose(self, *args: str) -> str:
        return self._run(["compose", "-p", self.git_project, "-f", str(self.git_file), *args], timeout=1800)

    def connect_forgejo(self):
        """Only the proxy and core join Forgejo's network. Needed again after either is recreated."""
        for name in (self.proxy, CORE_CONTAINER):
            try:
                self._run(["network", "connect", f"{self.git_project}_default", name], timeout=60)
            except DeployzError as error:
                if "already exists" not in error.message and "No such container" not in error.message:
                    raise

    def forgejo_exists(self) -> bool:
        return bool(self._run(["ps", "--all", "--quiet", "--filter", f"name=^{FORGEJO_CONTAINER}$"]).strip())

    def restore_forgejo(self, archive: Path):
        """Replace the volume with the archive."""
        self._git_compose("rm", "--stop", "--force")
        try:
            self._run(["volume", "rm", f"{self.git_project}_forgejo"], timeout=60)
        except DeployzError as error:
            if "no such volume" not in error.message.lower():
                raise
        self._git_compose("create", "--quiet-pull")
        with open(archive, "rb") as handle:
            done = subprocess.run(["docker", "run", "--rm", "--interactive", "--volumes-from", FORGEJO_CONTAINER,
                                   BACKUP_IMAGE, "tar", "xzf", "-", "-C", "/data"],
                                  stdin=handle, stderr=subprocess.PIPE, timeout=1800)
        if done.returncode:
            raise DeployzError(f"Wiederherstellen fehlgeschlagen: {done.stderr.decode()[-500:]}", status=502)

    def forgejo(self, *args: str) -> str:
        """Admin command in the Forgejo container. In Gitea the program is called gitea."""
        return self._run(["exec", "--user", "git", FORGEJO_CONTAINER, "sh", "-c",
                          'exec "$(command -v forgejo || command -v gitea)" "$@"', "sh", *args], timeout=120)

    def backup_forgejo(self, target: Path):
        """Back up the volume, paused briefly so that repositories and database match."""
        part = target.with_suffix(".part")
        try:
            self._run(["pause", FORGEJO_CONTAINER], timeout=60)
            paused = True
        except DeployzError as error:
            if "not running" not in error.message:
                raise
            paused = False
        try:
            with open(os.open(part, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "wb") as handle:
                done = subprocess.run(["docker", "run", "--rm", "--volumes-from", f"{FORGEJO_CONTAINER}:ro",
                                       BACKUP_IMAGE, "tar", "czf", "-", "-C", "/data", "."],
                                      stdout=handle, stderr=subprocess.PIPE, timeout=1800)
            if done.returncode:
                raise DeployzError(f"Backup von Forgejo fehlgeschlagen: {done.stderr.decode()[-500:]}")
            part.replace(target)
        finally:
            part.unlink(missing_ok=True)
            if paused:
                self._run(["unpause", FORGEJO_CONTAINER], timeout=60)

    def remove_image(self, image: str):
        try:
            self._run(["image", "rm", image], timeout=120)
        except DeployzError:
            pass

    def remove(self, app: str, env: str):
        if self._file(app, env).exists():
            self.disconnect_proxy(app, env)
            self.compose(app, env, "down", "--volumes", "--remove-orphans")
            self._file(app, env).unlink()
