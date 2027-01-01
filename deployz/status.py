"""Read-only status API for external services. Description: docs/STATUS-API.md.

Reads only from the database: no Docker or network call per request. It returns selected fields and
fixed messages only, never logs, error texts, repository URLs or environment variables.
"""
import ipaddress
import shutil
from datetime import datetime, timedelta, timezone

from . import __version__, config
from . import spec as specs
from .auth import Actor
from .db import now
from .deploy import ENVS, PROD, image_name

API_VERSION = "1"
STALE = timedelta(minutes=5)  # the watcher checks every minute
MESSAGES = {"healthy": "Health-Check erfolgreich.", "unhealthy": "Health-Check fehlgeschlagen.",
            "stopped": "Container läuft nicht."}


def utc(stamp: str | None) -> str | None:
    return stamp.replace("+00:00", "Z") if stamp else None


def fresh(stamp: str | None) -> bool:
    return bool(stamp) and datetime.now(timezone.utc) - datetime.fromisoformat(stamp) < STALE


class StatusApi:
    """Mixin for Service."""

    def record_health(self, app: str, env: str, healthy: bool, running: bool = True):
        message = MESSAGES["healthy" if healthy else "unhealthy" if running else "stopped"]
        self.db.run("INSERT INTO health VALUES (?,?,?,?,?,?) ON CONFLICT(app, env) DO UPDATE SET "
                    "healthy=excluded.healthy, running=excluded.running, message=excluded.message, "
                    "checked=excluded.checked", app, env, int(healthy), int(running), message, now())

    def forget_health(self, app: str, env: str):
        self.db.run("DELETE FROM health WHERE app=? AND env=?", app, env)

    def _public_base(self) -> str | None:
        """Address of the server in the network, if known (without a domain)."""
        for candidate in (self.db.setting("server_ip"), self.bind):
            try:
                address = ipaddress.ip_address(candidate or "")
            except ValueError:
                continue
            if not (address.is_loopback or address.is_unspecified):
                return str(address)
        return None

    def status_system(self, actor: Actor) -> dict:
        actor.require("status", actor.app)
        problems = []
        disk = shutil.disk_usage(self.data_dir)
        if disk.used / disk.total > 0.9:
            problems.append("Speicherplatz knapp.")
        if self.runner and self.runner_logged_in is False:
            problems.append("Test-Runner ist nicht bereit, Releases werden nicht getestet.")
        if self.db.setting("tls") == "production" and not self.certificate_status()["certificates"]:
            problems.append("Es liegt kein TLS-Zertifikat vor.")
        if self.watched_at and not fresh(self.watched_at):
            problems.append("Die Überwachung läuft nicht.")
        return {"instance_id": self.db.setting("instance_id"), "name": "deployz", "version": __version__,
                "api_version": API_VERSION,
                "health": {"status": "degraded" if problems else "ok", "message": " ".join(problems) or None},
                "update": None}

    def status_apps(self, actor: Actor) -> dict:
        actor.require("status", actor.app)
        entries = []
        for app in self.db.all("SELECT * FROM app ORDER BY name"):
            if actor.app not in (None, app["name"]):
                continue
            for env in ENVS:
                entry = self._status_entry(app, env)
                if entry:
                    entries.append(entry)
        return {"apps": entries}

    def _status_entry(self, app: dict, env: str) -> dict | None:
        name = app["name"]
        deployment = self.deployment(name, env)
        job = self.db.one("SELECT j.*, r.ref FROM job j LEFT JOIN release r ON r.id=j.release_id WHERE j.app=? "
                          "AND j.env=? AND j.kind IN ('release','promote','rollback') ORDER BY j.id DESC", name, env)
        if env != PROD and not deployment and not job:
            return None  # PROD is always listed, DEV only once something exists there
        release = spec = None
        if deployment:
            release = self.db.one("SELECT * FROM release WHERE id=?", deployment["release_id"])
            spec = specs.Spec.model_validate_json(deployment["compose"])
        health = self._status_health(name, env, deployment, spec)
        base, domain = self._public_base(), self.db.setting("base_domain")
        host_url = self.url(app, env)
        if "<server>" in host_url:  # without a domain: only if the address in the network is known
            host_url = f"http://{base}:{app[f'{env}_port']}" if base and self.bind != "127.0.0.1" else None
        manage = None
        if domain:
            scheme = "http" if self.db.setting("tls", "off") == "off" else "https"
            manage = f"{scheme}://{config.DASHBOARD_HOST}.{domain}/ui/apps/{name}"
        return {
            "id": f"{app['uid']}:{env}",
            "name": name if env == PROD else f"{name} ({env})",
            "description": self.mask(name, spec.description) if spec and spec.description else None,
            "group": env,
            "url": host_url if deployment else None,
            "manage_url": manage,
            "icon_url": None,
            "icon": spec.icon if spec else None,
            "status": self._status_of(deployment, job, health),
            "health": health,
            "version": release["ref"] if release else None,
            "image": image_name(name, release["sha"]) if release else None,
            "commit": release["sha"] if release else None,
            "update": self._status_update(app, env, deployment),
            "last_deployment": {
                "status": job["status"], "version": job["ref"], "started_at": utc(job["created"]),
                "finished_at": utc(job["finished"])} if job else None,
            "host": base,
        }

    def _status_health(self, app: str, env: str, deployment: dict | None, spec) -> dict:
        unknown = {"status": "unknown", "message": None, "checked_at": None}
        if not deployment or deployment["state"] == "stopped":
            return unknown
        row = self.db.one("SELECT * FROM health WHERE app=? AND env=?", app, env)
        if not row or not fresh(row["checked"]):
            return {**unknown, "checked_at": utc(row["checked"]) if row else None}
        checked = utc(row["checked"])
        if row["healthy"] and spec.web.health is None:
            return {"status": "none", "checked_at": checked,
                    "message": "Kein Health-Check eingerichtet; geprüft wird nur, ob / antwortet."}
        return {"status": "healthy" if row["healthy"] else "unhealthy", "message": row["message"],
                "checked_at": checked}

    def _status_of(self, deployment: dict | None, job: dict | None, health: dict) -> str:
        if job and job["status"] in ("queued", "running"):
            return "deploying"
        if not deployment:
            return "failed" if job and job["status"] == "failed" else "unknown"
        if deployment["state"] in ("stopped", "failed"):
            return deployment["state"]
        row = self.db.one("SELECT * FROM health WHERE app=? AND env=?", deployment["app"], deployment["env"])
        if not row or not fresh(row["checked"]):
            return "unknown"
        if not row["running"]:
            return "failed"
        return "running" if row["healthy"] else "degraded"

    def _status_update(self, app: dict, env: str, deployment: dict | None) -> dict | None:
        """PROD only: is a tested, newer version ready?"""
        if env != PROD or not deployment:
            return None
        newest = self.db.one("SELECT * FROM release WHERE app=? AND (dev_only IS NULL OR id=?) ORDER BY id DESC",
                             app["name"], deployment["release_id"])
        if newest["id"] == deployment["release_id"]:
            return {"available": False, "version": None} if app["auto_release"] else None
        ready = self.db.one("SELECT ref FROM release WHERE app=? AND status='ready' AND dev_only IS NULL "
                            "AND id>? ORDER BY id DESC",
                            app["name"], deployment["release_id"])
        return {"available": True, "version": ready["ref"]} if ready else None
