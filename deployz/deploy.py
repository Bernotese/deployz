"""Build, blue/green switch, promotion, rollback and backup."""
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

from . import spec as specs
from .db import now
from .docker import compose_file, container
from .errors import DeployzError
from .traefik import PRIVATE_RANGES, own_addresses

DEV, PROD = "dev", "prod"
ENVS = (DEV, PROD)
KEEP_BACKUPS = 5


def image_name(app: str, sha: str) -> str:
    return f"deployz/{app}:{sha}"


class Deployer:
    """Mixin for Service: needs db, docker, traefik, data_dir and the helpers there."""

    def host(self, app: str, env: str) -> str:
        domain = self.db.setting("base_domain")
        return f"{app}{'-dev' if env == DEV else ''}.{domain}" if domain else ""

    def url(self, app: dict, env: str) -> str:
        host = self.host(app["name"], env)
        if not host:
            return f"http://<server>:{app[f'{env}_port']}"
        return f"{'http' if self.db.setting('tls', 'off') == 'off' else 'https'}://{host}"

    def write_route(self, app: str, env: str, slot: str, port: int):
        # DEV only from the LAN; core itself must always get through for test runs.
        lan = (self.db.setting("lan_ranges") or PRIVATE_RANGES) + own_addresses() if env == DEV else None
        self.traefik.route(f"{app}-{env}", self.host(app, env), f"http://{container(app, env, slot)}:{port}",
                           self.db.setting("base_domain", ""), self.db.setting("tls", "off"), lan,
                           internal_only=own_addresses())

    def deployment(self, app: str, env: str) -> dict | None:
        return self.db.one("SELECT * FROM deployment WHERE app=? AND env=?", app, env)

    def _compose_for(self, app: dict, env: str, slot: str, spec: specs.Spec, release: dict) -> dict:
        port = None if self.db.setting("base_domain") else app[f"{env}_port"]
        self.ensure_secrets(app["name"], env, spec)
        return compose_file(spec, app["name"], env, slot, image_name(app["name"], release["sha"]),
                            self._secrets(app["name"], env), port, release["ref"], self.bind)

    def switch(self, app: dict, env: str, release: dict, spec: specs.Spec, log) -> None:
        """Start the new version next to the old one and switch only after a healthy check.

        With strategy=recreate (or without a domain, because of fixed ports) the old one is stopped
        first and started again on failure.
        """
        name = app["name"]
        self.ensure_image(app, release, log)
        current = self.deployment(name, env)
        old = self.docker.read(name, env)
        old_slot = current["slot"] if current else None
        slot = "green" if old_slot == "blue" else "blue"
        old_web = (old or {}).get("services", {}).get(f"web-{old_slot}")
        stop_first = spec.strategy == "recreate" or not self.db.setting("base_domain")
        target = self._compose_for(app, env, slot, spec, release)

        # The old web version stays defined together with its services (depends_on) until the switch.
        previous = {k: v for k, v in (old or {}).get("services", {}).items() if not k.startswith("web-")}
        both = {**target, "services": {**previous, **target["services"]},
                "volumes": {**(old or {}).get("volumes", {}), **target["volumes"]}}
        if old_web:
            both["services"][f"web-{old_slot}"] = old_web
        self.docker.write(name, env, both)
        stopped = False
        try:
            if spec.services:
                log(self.docker.compose(name, env, "up", "--detach", *sorted(spec.services)))
            if old_web and stop_first:
                self.docker.compose(name, env, "stop", f"web-{old_slot}")
                stopped = True
            log(self.docker.compose(name, env, "up", "--detach", "--no-deps", f"web-{slot}"))
            self.docker.connect_proxy(name, env)
            self.docker.wait_healthy(name, env, slot, spec.web.port, spec.web.health_path, self.health_timeout)
            if env == DEV and spec.seed:
                log(self.docker.exec_web(name, env, slot, spec.seed))
        except DeployzError:
            try:
                log(self.docker.logs(name, env, 50))
                self.docker.compose(name, env, "rm", "--stop", "--force", f"web-{slot}")
            except DeployzError as error:
                log(error.message)
            if old_web:
                self.docker.write(name, env, old)
                if stopped:
                    self.docker.compose(name, env, "start", f"web-{old_slot}")
                    before = specs.Spec.model_validate_json(current["compose"])
                    try:
                        self.docker.wait_healthy(name, env, old_slot, before.web.port, before.web.health_path,
                                                 self.health_timeout)
                    except DeployzError as error:
                        self._state(name, env, "failed")
                        log(f"Auch die vorherige Version antwortet nicht: {error.message}")
                        raise
                log("Die vorherige Version läuft weiter.")
            raise

        self.write_route(name, env, slot, spec.web.port)
        self.db.run("INSERT INTO deployment (app, env, release_id, compose, slot, state, updated) "
                    "VALUES (?,?,?,?,?,'running',?) ON CONFLICT(app, env) DO UPDATE SET "
                    "release_id=excluded.release_id, compose=excluded.compose, slot=excluded.slot, "
                    "state='running', updated=excluded.updated",
                    name, env, release["id"], spec.model_dump_json(), slot, now())
        self.record_health(name, env, True)
        self.db.run("INSERT INTO history (app, env, release_id, spec, at) VALUES (?,?,?,?,?)",
                    name, env, release["id"], spec.model_dump_json(), now())
        if self.db.setting("base_domain"):
            # Traefik needs a moment for the new route; only then is the job really done
            # and the old version (with its running requests) may go.
            time.sleep(self.switch_delay)
        if old_web:
            self.docker.compose(name, env, "rm", "--stop", "--force", f"web-{old_slot}")
        self.docker.write(name, env, target)
        log(self.docker.compose(name, env, "up", "--detach", "--remove-orphans"))

    def ensure_image(self, app: dict, release: dict, log):
        """Pruned or lost images are rebuilt from the same commit."""
        image = image_name(app["name"], release["sha"])
        if self.docker.image_exists(image):
            return
        log(f"Image {image} fehlt, wird neu gebaut.")
        with tempfile.TemporaryDirectory() as tmp:
            checkout = Path(tmp) / "repo"
            self.git().checkout(app["repo_url"], release["sha"], checkout)
            log(self.docker.build(specs.load(checkout, app["path"])[1], image))

    # ---- Jobs

    def job_release(self, job: dict, release: dict, log, status):
        app = self._app(job["app"])
        name, sha = app["name"], release["sha"]
        status("building")
        with tempfile.TemporaryDirectory() as tmp:
            checkout = Path(tmp) / "repo"
            git = self.git()
            git.checkout(app["repo_url"], sha, checkout)
            spec, context = specs.load(checkout, app["path"])
            if spec.name != name:
                raise DeployzError(f"deployz.yaml heißt '{spec.name}', die App ist als '{name}' registriert.")
            log(self.docker.build(context, image_name(name, sha)))
            if spec.checks:
                log("== Tests der App")
                log(self.docker.check(context, image_name(name, sha), spec.checks, spec.resources))
            live = self.db.one("SELECT r.sha FROM deployment d JOIN release r ON r.id=d.release_id "
                               "WHERE d.app=? AND d.env=?", name, PROD)
            subject = git.changes(checkout, live["sha"] if live else None)
            dev_only = git.prod_obstacle(checkout, release["ref"], sha)
        self.db.run("UPDATE release SET spec=?, subject=?, dev_only=? WHERE id=?",
                    spec.model_dump_json(), subject, dev_only, release["id"])
        if dev_only:
            log(f"Nur DEV: {dev_only}")
        status("dev_deploy")
        self.switch(app, DEV, release, spec, log)
        status("testing")

    def job_promote(self, job: dict, release: dict, log, status):
        if release["dev_only"]:
            raise DeployzError(f"Dieses Release geht nur auf DEV. {release['dev_only']}")
        app = self._app(job["app"])
        name = app["name"]
        spec = specs.Spec.model_validate_json(release["spec"])
        status("promoting")
        previous = self.deployment(name, PROD)
        if previous:
            log(f"Backup: {self.backup_now(name, PROD) or 'keine Volumes'}")
        self.switch(app, PROD, release, spec, log)
        if previous and previous["release_id"] != release["id"]:
            self.db.run("UPDATE release SET status='superseded' WHERE id=? AND status='live'",
                        previous["release_id"])
        status("live")
        self.prune_images(name)

    def job_rollback(self, job: dict, release: dict, log, status):
        app = self._app(job["app"])
        env = job["env"]
        entry = self.db.one("SELECT spec FROM history WHERE app=? AND env=? AND release_id=? ORDER BY id DESC",
                            app["name"], env, release["id"])
        current = self.deployment(app["name"], env)
        self.switch(app, env, release, specs.Spec.model_validate_json(entry["spec"]), log)
        if env == PROD:
            self.db.run("UPDATE release SET status='rolled_back' WHERE id=?", current["release_id"])
            self.db.run("UPDATE release SET status='live' WHERE id=?", release["id"])

    def rollback_target(self, app: str, env: str) -> dict:
        """The last other version that ran here and was not rolled back itself."""
        current = self.deployment(app, env)
        row = current and self.db.one(
            "SELECT r.* FROM history h JOIN release r ON r.id=h.release_id WHERE h.app=? AND h.env=? "
            "AND h.release_id != ? AND r.status != 'rolled_back' ORDER BY h.id DESC", app, env,
            current["release_id"])
        if not row:
            raise DeployzError(f"Für '{app}' gibt es auf {env} keine frühere Version.", status=409)
        return row

    def backup_now(self, app: str, env: str) -> str:
        root = self.backup_dir / app / env
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%f")
        if not self.docker.backup(app, env, root / stamp):
            return ""
        for old in sorted(p for p in root.iterdir() if p.is_dir())[:-KEEP_BACKUPS]:
            for file in old.iterdir():
                file.unlink()
            old.rmdir()
        return stamp

    def prune_images(self, app: str):
        keep = {r["sha"] for r in self.db.all(
            "SELECT sha FROM release WHERE app=? AND (id IN (SELECT release_id FROM deployment) "
            "OR id IN (SELECT release_id FROM history WHERE app=? ORDER BY id DESC LIMIT 6))", app, app)}
        for row in self.db.all("SELECT sha FROM release WHERE app=? AND status IN "
                               "('superseded','rolled_back','failed')", app):
            if row["sha"] not in keep:
                self.docker.remove_image(image_name(app, row["sha"]))

    def reconcile(self):
        """Restore proxy networks and routes after a restart or a configuration change."""
        for row in self.db.all("SELECT * FROM deployment"):
            try:
                self.docker.connect_proxy(row["app"], row["env"])
                spec = specs.Spec.model_validate_json(row["compose"])
                self.write_route(row["app"], row["env"], row["slot"], spec.web.port)
            except DeployzError as error:
                self.db.event("deployz", "reconcile_failed", row["app"], self.mask(row["app"], error.message)[:500])
