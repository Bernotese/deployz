"""The single service layer. REST, MCP and the web UI only call these methods."""
import ipaddress
import os
import re
import secrets
import string
import threading
import uuid
from collections import defaultdict
from pathlib import Path

from . import config
from . import spec as specs
from .auth import Actor
from .bundled import BundledForgejo
from .cloudflare import API as CLOUDFLARE_API, Cloudflare
from .db import DB, now
from .deploy import DEV, ENVS, PROD, Deployer
from .docker import Docker
from .egress import Egress
from .errors import DeployzError
from .findings import Findings
from .git import FINAL_TAG, Git
from .notify import Notifications
from .pipeline import Pipeline
from .repos import Repos
from .status import StatusApi
from .tester import RunnerClient, Tester
from .traefik import PRIVATE_RANGES, Traefik
from .vault import Vault
from .watcher import Watcher



SYSTEM = Actor("deployz", "admin")
UNCHECKED = "Die Herkunft wird erst beim Build geprüft."


def random_secret(length: int) -> str:
    """Letters and digits only (URL-safe), with at least one uppercase and one lowercase letter and one digit."""
    alphabet = string.ascii_letters + string.digits
    while True:
        value = "".join(secrets.choice(alphabet) for _ in range(length))
        if any(c.islower() for c in value) and any(c.isupper() for c in value) and any(c.isdigit() for c in value):
            return value


class Service(Deployer, Tester, Findings, Watcher, Notifications, StatusApi, Pipeline,
              BundledForgejo, Repos):
    dashboard_url = "http://deployz-core:8080"
    poll_interval = 60

    def __init__(self, data_dir: Path, allow_local_repos: bool = False, health_timeout: int = 90,
                 docker: Docker | None = None, traefik_dir: Path | None = None, switch_delay: float = 4,
                 cloudflare_api: str = CLOUDFLARE_API, runner: RunnerClient | None = None,
                 proxy_host: str = "deployz-traefik"):
        data_dir.mkdir(parents=True, exist_ok=True)
        os.chmod(data_dir, 0o700)
        self.data_dir = data_dir
        self.backup_dir = Path(os.getenv("DEPLOYZ_BACKUPS") or data_dir / "backups")
        self.backup_dir.mkdir(parents=True, exist_ok=True)
        os.chmod(self.backup_dir, 0o700)
        self.db = DB(data_dir / "deployz.db")
        self.traefik = Traefik(traefik_dir or data_dir / "traefik")
        self.switch_delay = switch_delay
        self.cloudflare_api = cloudflare_api
        self.vault = Vault(data_dir)
        self.docker = docker or Docker(data_dir)
        self.allow_local_repos = allow_local_repos
        self.health_timeout = health_timeout
        self.locks: dict[str, threading.RLock] = defaultdict(threading.RLock)
        self.wakeup = threading.Event()
        self.claim_lock = threading.Lock()
        self.agent_lock = threading.Lock()  # only one agent run at a time
        self.runner, self.proxy_host = runner, proxy_host
        self.bind = os.getenv("DEPLOYZ_BIND") or "127.0.0.1"
        self.issue_lock = threading.Lock()
        self.notify_wakeup = threading.Event()
        self.report_lock = threading.Lock()
        self.report_tries: dict[tuple[int, str], int] = {}
        self.watch_state: dict = {}
        self.watched_at: str | None = None
        self.runner_logged_in: bool | None = None
        self.egress = Egress(os.getenv("HTTPS_PROXY", ""))

    def sealed_setting(self, key: str) -> str | None:
        sealed = self.db.setting(key)
        return self.vault.open(sealed.encode()) if sealed else None

    def cloudflare(self) -> Cloudflare | None:
        token = self.sealed_setting("cloudflare_token")
        return Cloudflare(token, self.cloudflare_api) if token else None

    def git(self) -> Git:
        return Git([(f.url, f.token, f.internal) for f in self.forges()], self.allow_local_repos)

    def poll_tags(self):
        """New version tags become releases automatically. On the first run existing ones count as known."""
        for app in self.db.all("SELECT * FROM app WHERE auto_release=1"):
            key = f"tagset:{app['name']}"
            try:
                tags = self.git().tags(app["repo_url"])
                seen = self.db.setting(key)
                old = self.db.setting(f"tags:{app['name']}")  # state before 0.4.0: did not know rc tags
                if seen is None and old is not None:
                    seen = old + [t for t in tags if not FINAL_TAG.match(t)]
                new = [t for t in tags if seen is not None and t not in seen]
                # The newest final and the newest rc version each; the final one first.
                for group in ([t for t in new if FINAL_TAG.match(t)], [t for t in new if not FINAL_TAG.match(t)]):
                    if group:
                        self.create_release(SYSTEM, app["name"], group[-1])
                self.db.set_setting(key, sorted(set(tags) | set(seen or [])))
            except Exception as error:  # an unreachable repository must not hold up the others
                self.db.event("deployz", "poll_failed", app["name"], self.mask(app["name"], str(error))[:300])

    # ---- Configuration

    def configure(self, base_domain: str | None = None, tls: str | None = None, acme_email: str | None = None,
                  cloudflare_token: str | None = None, lan_ranges: list[str] | None = None,
                  gitlab_url: str | None = None, gitlab_token: str | None = None,
                  forgejo_url: str | None = None, forgejo_token: str | None = None):
        """Stores settings (None = unchanged) and applies them to the proxy."""
        if base_domain and not re.match(r"^([a-z0-9-]+\.)+[a-z]{2,}$", base_domain):
            raise DeployzError(f"'{base_domain}' ist keine gültige Domain.")
        if tls and tls not in ("off", "staging", "production"):
            raise DeployzError("tls ist off, staging oder production.")
        for url in (gitlab_url, forgejo_url):
            if url and not url.startswith(("https://", "http://") if self.allow_local_repos else "https://"):
                raise DeployzError("Die Adresse der Git-Plattform muss mit https:// beginnen.")
        for cidr in lan_ranges or []:
            try:
                ipaddress.ip_network(cidr)
            except ValueError as error:
                raise DeployzError(f"'{cidr}' ist kein Netz (z. B. 192.168.1.0/24).") from error
        plain = {"base_domain": base_domain, "tls": tls, "acme_email": acme_email, "lan_ranges": lan_ranges,
                 "gitlab_url": gitlab_url.rstrip("/") if gitlab_url else gitlab_url,
                 "forgejo_url": forgejo_url.rstrip("/") if forgejo_url else forgejo_url}
        for key, value in plain.items():
            if value is not None:
                self.db.set_setting(key, value)
        for key, value in {"cloudflare_token": cloudflare_token, "gitlab_token": gitlab_token,
                           "forgejo_token": forgejo_token}.items():
            if value:
                self.db.set_setting(key, self.vault.seal(value).decode())
        if self.db.setting("lan_ranges") is None:
            self.db.set_setting("lan_ranges", PRIVATE_RANGES)
        self.apply_proxy()

    def apply_proxy(self):
        domain, tls = self.db.setting("base_domain", ""), self.db.setting("tls", "off")
        if self.db.setting("forgejo_internal"):  # before the routes: they contain the addresses of core
            try:
                self.docker.connect_forgejo()
            except DeployzError as error:
                self.db.event("deployz", "reconcile_failed", None, f"Forgejo: {error.message}"[:300])
        changed = self.traefik.write_static(domain, tls, self.db.setting("acme_email", ""))
        token = self.sealed_setting("cloudflare_token")
        if token:
            changed = self.traefik.write_token(token) or changed
        if domain:  # no internal route: apps must not reach the dashboard
            self.traefik.route("dashboard", f"{config.DASHBOARD_HOST}.{domain}", self.dashboard_url, domain, tls,
                               self.db.setting("lan_ranges"), internal_only=[])
        self.route_forgejo(domain, tls)
        if changed:
            self.docker.restart_proxy()
        self.reconcile()

    def certificate_status(self) -> dict:
        tls = self.db.setting("tls", "off")
        return {"tls": tls, "certificates": self.traefik.certificates(tls) if tls != "off" else []}

    # ---- Apps

    def _app(self, name: str) -> dict:
        app = self.db.one("SELECT * FROM app WHERE name=?", name)
        if not app:
            raise DeployzError(f"App '{name}' gibt es nicht.", "Mit POST /api/v1/apps registrieren.", 404)
        return app

    def list_apps(self, actor: Actor) -> list[dict]:
        actor.require("read")
        names = [r["name"] for r in self.db.all("SELECT name FROM app ORDER BY name")]
        return [self.get_app(actor, n) for n in names if actor.app in (None, n)]

    def get_app(self, actor: Actor, name: str) -> dict:
        actor.require("read", name)
        app = self._app(name)
        app["deployments"] = self.db.all(
            "SELECT d.env, d.state, d.updated, r.ref, r.sha, r.id AS release_id FROM deployment d "
            "JOIN release r ON r.id=d.release_id WHERE d.app=?", name)
        app["urls"] = {env: self.url(app, env) for env in ENVS}
        app["secrets"] = self.db.all("SELECT env, name FROM secret WHERE app=? ORDER BY env, name", name)
        return app

    @staticmethod
    def _check_path(path: str) -> str:
        parts = Path(path).parts
        if Path(path).is_absolute() or ".." in parts:
            raise DeployzError("'path' muss relativ zum Repository sein.")
        return path

    def _check_name(self, name: str):
        if not re.match(specs.NAME, name) or name.endswith("-dev") or name in config.RESERVED:
            raise DeployzError(f"Ungültiger App-Name '{name}'.",
                               f"Kleinbuchstaben, Ziffern, '-'. Nicht {' oder '.join(sorted(config.RESERVED))}, "
                               "nicht auf '-dev' endend.")

    def register_app(self, actor: Actor, name: str, repo_url: str, path: str = ".") -> dict:
        actor.require("admin")
        self._check_name(name)
        self.git().check_url(repo_url)
        self._check_path(path)
        with self.locks["_apps"]:
            if self.db.one("SELECT 1 FROM app WHERE name=?", name):
                raise DeployzError(f"App '{name}' existiert bereits.", status=409)
            domain, cloudflare = self.db.setting("base_domain"), self.cloudflare()
            if domain and cloudflare:
                for host in (self.host(name, PROD), self.host(name, DEV)):
                    if cloudflare.name_taken(host):
                        raise DeployzError(f"'{host}' hat schon einen DNS-Eintrag.", "Anderen App-Namen wählen.", 409)
            used = {p for r in self.db.all("SELECT dev_port, prod_port FROM app") for p in r.values()}
            free = (p for p in config.APP_PORTS if p not in used)
            # New apps: PROD only after approval.
            self.db.run("INSERT INTO app (name, repo_url, path, dev_port, prod_port, promotion, created, uid) "
                        "VALUES (?,?,?,?,?,'approval',?,?)", name, repo_url, path, next(free), next(free), now(),
                        uuid.uuid4().hex)
        self.db.event(actor.name, "register_app", name, repo_url)
        return self.get_app(actor, name)

    def update_app(self, actor: Actor, name: str, repo_url: str | None = None, path: str | None = None,
                   auto_release: bool | None = None, promotion: str | None = None,
                   daily_check: bool | None = None) -> dict:
        actor.require("admin", name)
        before = self._app(name)["repo_url"]
        if repo_url:
            self.git().check_url(repo_url)
        if path:
            self._check_path(path)
        if promotion not in (None, "auto", "approval"):
            raise DeployzError("promotion ist auto oder approval.")
        changes = {"repo_url": repo_url, "path": path, "promotion": promotion,
                   "auto_release": None if auto_release is None else int(auto_release),
                   "daily_check": None if daily_check is None else int(daily_check)}
        for column, value in changes.items():
            if value is not None:
                self.db.run(f"UPDATE app SET {column}=? WHERE name=?", value, name)
        if repo_url and repo_url != before:
            with self.issue_lock:
                self.relink_issues(name, repo_url)
        self.db.event(actor.name, "update_app", name)
        return self.get_app(actor, name)

    def remove_app(self, actor: Actor, name: str, confirm: str):
        actor.require("admin", name)
        self._app(name)
        if confirm != name:
            raise DeployzError("Löschen entfernt auch alle Daten.", f"Zur Bestätigung confirm={name} angeben.")
        with self.locks[name]:
            if self.db.one("SELECT 1 FROM job WHERE app=? AND status IN ('queued','running')", name):
                raise DeployzError("Für diese App läuft noch ein Job.", "Warten, bis er fertig ist.", 409)
            for env in ENVS:
                self.docker.remove(name, env)
                self.traefik.remove(f"{name}-{env}")
            for table in ("secret", "release", "deployment", "history", "job", "finding", "notification", "health"):
                self.db.run(f"DELETE FROM {table} WHERE app=?", name)
            self.db.run("DELETE FROM app WHERE name=?", name)
            self.db.run("DELETE FROM setting WHERE key=?", f"tagset:{name}")
            self.db.run("DELETE FROM setting WHERE key=?", f"pullset:{name}")
            self.db.run("DELETE FROM setting WHERE key IN (?,?,?)", f"tags:{name}", f"daily:{name}",
                        f"autorollback:{name}")
        self.db.event(actor.name, "remove_app", name)

    # ---- Secrets

    def set_secret(self, actor: Actor, app: str, env: str, name: str, value: str):
        self._env(env)
        actor.require("deploy-dev" if env == DEV else "admin", app)
        self._app(app)
        if not re.match(specs.ENV_NAME, name):
            raise DeployzError(f"'{name}' ist kein gültiger Variablenname.")
        self.db.run("INSERT INTO secret (app, env, name, value, public) VALUES (?,?,?,?,0) ON CONFLICT(app, env, name) "
                    "DO UPDATE SET value=excluded.value, public=0", app, env, name, self.vault.seal(value))
        self.db.event(actor.name, "set_secret", app, f"{env}/{name}")

    def _secrets(self, app: str, env: str) -> dict[str, str]:
        rows = self.db.all("SELECT name, value FROM secret WHERE app=? AND env=?", app, env)
        return {r["name"]: self.vault.open(r["value"]) for r in rows}

    def ensure_secrets(self, app: str, env: str, spec: specs.Spec):
        """Create declared secrets. Random ones stay as they are; fixed values follow deployz.yaml."""
        for name, rule in spec.secrets.items():
            row = self.db.one("SELECT public FROM secret WHERE app=? AND env=? AND name=?", app, env, name)
            if row and not row["public"]:
                continue  # already generated or set by hand
            value = rule.value if rule.value is not None else random_secret(rule.length)
            self.db.run("INSERT INTO secret (app, env, name, value, public) VALUES (?,?,?,?,?) "
                        "ON CONFLICT(app, env, name) DO UPDATE SET value=excluded.value, public=excluded.public",
                        app, env, name, self.vault.seal(value), int(rule.value is not None))

    def read_secrets(self, actor: Actor, app: str, env: str) -> dict[str, str]:
        """Values for tokens: DEV only, PROD for no role at all."""
        self._env(env)
        if env != DEV:
            raise DeployzError("PROD-Werte gibt kein Token heraus.", "Ein Mensch sieht sie im Dashboard.", 403)
        actor.require("deploy-dev", app)
        self._app(app)
        self.db.event(actor.name, "read_secrets", app, env)
        return self._secrets(app, DEV)

    def mask(self, app: str, text: str) -> str:
        # Fixed values are in the repository and not secret; masking "admin" everywhere would ruin the logs.
        values = {self.vault.open(r["value"]) for r in
                  self.db.all("SELECT value FROM secret WHERE app=? AND public=0", app)}
        values = {v for v in values if len(v) >= 4}
        for value in sorted(values, key=len, reverse=True):
            text = text.replace(value, "***")
        return text

    # ---- Releases and jobs

    def create_release(self, actor: Actor, app: str, ref: str, label: str | None = None) -> dict:
        """label: display name instead of ref, e.g. the branch of a commit SHA."""
        actor.require("deploy-dev", app)
        record = self._app(app)
        sha = self.git().resolve(record["repo_url"], ref)
        ref = label or ref
        with self.locks["_releases"]:
            release = self.db.one("SELECT * FROM release WHERE app=? AND sha=?", app, sha)
            # A final tag on a commit that was DEV only so far (e.g. first rc, then final, or merged
            # in the meantime): deploy, check and test it again.
            recheck = bool(release and release["dev_only"] and FINAL_TAG.match(ref) and not (
                release["ref"] == ref and self.db.one("SELECT 1 FROM job WHERE release_id=? AND kind='release' "
                                                      "AND status IN ('queued','running')", release["id"])))
            if release and release["status"] != "failed" and not recheck:
                job = self.db.one("SELECT id FROM job WHERE release_id=? ORDER BY id DESC", release["id"])
                return {**release, "job_id": job["id"], "created_new": False}
            if release:
                release_id = release["id"]
                self.db.run("UPDATE release SET status='queued', error=NULL, ref=?, dev_only=?, reported=NULL WHERE id=?",
                            ref, UNCHECKED, release_id)
            else:
                release_id = self.db.run(
                    "INSERT INTO release (app, ref, sha, status, dev_only, created) VALUES (?,?,?,'queued',?,?)",
                    app, ref, sha, UNCHECKED, now())
            job_id = self.enqueue("release", app, release_id, DEV)
        self.db.event(actor.name, "create_release", app, f"{ref} {sha[:12]}")
        return {**self.db.one("SELECT * FROM release WHERE id=?", release_id),
                "job_id": job_id, "created_new": True}

    def get_release(self, actor: Actor, release_id: int) -> dict:
        release = self.db.one("SELECT * FROM release WHERE id=?", release_id)
        actor.require("read", release["app"] if release else None)
        if not release:
            raise DeployzError(f"Release {release_id} gibt es nicht.", status=404)
        return release

    def list_releases(self, actor: Actor, app: str) -> list[dict]:
        actor.require("read", app)
        self._app(app)
        return self.db.all("SELECT * FROM release WHERE app=? ORDER BY id DESC", app)

    def get_job(self, actor: Actor, job_id: int) -> dict:
        job = self.db.one("SELECT * FROM job WHERE id=?", job_id)
        actor.require("read", job["app"] if job else None)
        if not job:
            raise DeployzError(f"Job {job_id} gibt es nicht.", status=404)
        return job

    def enqueue(self, kind: str, app: str, release_id: int, env: str) -> int:
        job_id = self.db.run(
            "INSERT INTO job (kind, app, release_id, env, status, created) VALUES (?,?,?,?,'queued',?)",
            kind, app, release_id, env, now())
        self.wakeup.set()
        return job_id

    def _busy(self, app: str):
        if self.db.one("SELECT 1 FROM job WHERE app=? AND kind IN ('promote','rollback') "
                       "AND status IN ('queued','running')", app):
            raise DeployzError("Für diese App läuft schon eine Promotion oder ein Rollback.", "Kurz warten.", 409)

    def promote(self, actor: Actor, release_id: int, force: bool = False) -> dict:
        release = self.get_release(actor, release_id)
        actor.require("promote", release["app"])
        with self.locks["_releases"]:
            release = self.get_release(actor, release_id)
            self._busy(release["app"])
            self.check_promotable(actor, release, force)
            job_id = self.enqueue("promote", release["app"], release_id, PROD)
        self.db.event(actor.name, "promote", release["app"], f"release {release_id}{' (erzwungen)' if force else ''}")
        return {"release_id": release_id, "job_id": job_id}

    def check_promotable(self, actor: Actor, release: dict, force: bool):
        if release["dev_only"]:  # not even with force
            raise DeployzError(f"Dieses Release geht nur auf DEV. {release['dev_only']}",
                               f"Nach PROD: Commit auf {config.PROD_BRANCH} bringen und dort einen Tag vX.Y.Z setzen.", 409)
        if release["status"] in ("ready", "superseded", "rolled_back"):
            return
        if release["status"] in ("testing", "blocked"):
            if force:  # deliberate decision of an admin to skip the test
                actor.require("admin", release["app"])
                return
            raise DeployzError(f"Release ist '{release['status']}', der Test ist nicht bestanden.",
                               "Test abwarten oder als admin mit force=true befördern.", 409)
        raise DeployzError(f"Release im Status '{release['status']}' kann nicht nach PROD.",
                           "Es muss auf DEV erfolgreich gewesen sein.", 409)

    def rollback(self, actor: Actor, app: str, env: str) -> dict:
        self._env(env)
        actor.require("deploy-dev" if env == DEV else "promote", app)
        self._app(app)
        with self.locks["_releases"]:
            self._busy(app)
            target = self.rollback_target(app, env)
            job_id = self.enqueue("rollback", app, target["id"], env)
        self.db.event(actor.name, "rollback", app, f"{env} -> release {target['id']} ({target['ref']})")
        return {"release_id": target["id"], "job_id": job_id}

    def backup(self, actor: Actor, app: str, env: str) -> dict:
        self._env(env)
        actor.require("deploy-dev" if env == DEV else "promote", app)
        self._app(app)
        with self.locks[app]:
            name = self.backup_now(app, env)
        self.db.event(actor.name, "backup", app, f"{env} {name}")
        return {"backup": name or None}

    def recover(self):
        """After a restart: mark interrupted jobs as failed."""
        message = "deployz wurde während des Jobs neu gestartet. Aktion erneut auslösen."
        for job in self.db.all("SELECT * FROM job WHERE status='running'"):
            self._finish(job, "failed", message)

    def _finish(self, job: dict, status: str, error: str | None = None):
        self.db.run("UPDATE job SET status=?, error=?, finished=? WHERE id=?", status, error, now(), job["id"])
        try:
            self.notify_job(job, status, error)
        except Exception as problem:  # a notification must not change the outcome of the job
            self.db.event("deployz", "notify_failed", job["app"], str(problem)[:300])
        if status != "failed":
            return
        if job["kind"] == "release":
            self.db.run("UPDATE release SET status='failed', error=? WHERE id=?", error, job["release_id"])
        elif job["kind"] == "promote":
            self.db.run("UPDATE release SET status='rolled_back', error=? WHERE id=?", error, job["release_id"])
        elif job["kind"] == "test":  # never count this as passed
            self.db.run("UPDATE release SET error=? WHERE id=?", error, job["release_id"])

    def claim_job(self, kinds: tuple[str, ...]) -> dict | None:
        marks = ",".join("?" * len(kinds))
        with self.claim_lock:
            job = self.db.one(f"SELECT * FROM job j WHERE status='queued' AND kind IN ({marks}) AND NOT EXISTS "
                              "(SELECT 1 FROM job r WHERE r.app=j.app AND r.status='running' AND "
                              "(r.kind NOT IN ('test','walk') OR j.kind IN ('release','test','walk'))) "
                              # A new release may only replace DEV once the waiting test has run.
                              "AND NOT (j.kind='release' AND EXISTS (SELECT 1 FROM job q WHERE q.app=j.app AND "
                              "q.kind='test' AND q.status='queued')) ORDER BY id LIMIT 1", *kinds)
            if job:
                self.db.run("UPDATE job SET status='running' WHERE id=?", job["id"])
            return job

    def run_next_job(self, kinds: tuple[str, ...] = ("release", "promote", "rollback", "test", "walk")) -> bool:
        job = self.claim_job(kinds)
        if not job:
            return False
        release = self.db.one("SELECT * FROM release WHERE id=?", job["release_id"])

        def log(text):
            self._log(job, text)

        def status(value):
            self.db.run("UPDATE release SET status=?, error=NULL WHERE id=?", value, release["id"])
            log(f"== {value}")

        try:
            handler = getattr(self, f"job_{job['kind']}")
            if job["kind"] in ("test", "walk"):  # without the app lock, so a rollback does not wait for the test
                handler(job, release, log, status)
            else:
                with self.locks[job["app"]]:
                    handler(job, release, log, status)
            self._finish(job, "succeeded")
            self.db.event("deployz", f"{job['kind']}_succeeded", job["app"], f"release {job['release_id']}")
            self.after_job(job)
        except Exception as error:  # a broken job must not end the worker
            message = error.message if isinstance(error, DeployzError) else f"{type(error).__name__}: {error}"
            self._finish(job, "failed", self.mask(job["app"], message))
            self.db.event("deployz", f"{job['kind']}_failed", job["app"], f"release {job['release_id']}")
        return True

    def after_job(self, job: dict):
        waiting = self.db.one("SELECT 1 FROM job WHERE release_id=? AND kind IN ('release','test') "
                              "AND status='queued'", job["release_id"])
        if job["kind"] == "release" and self.runner and not waiting:
            self.enqueue("test", job["app"], job["release_id"], DEV)

    def _log(self, job: dict, text: str):
        text = self.mask(job["app"], text)[-20000:]
        self.db.run("UPDATE job SET log = log || ? WHERE id=?", text.rstrip() + "\n", job["id"])

    # ---- Instances

    @staticmethod
    def _env(env: str):
        if env not in ENVS:
            raise DeployzError(f"Unbekannte Umgebung '{env}'.", "dev oder prod", 404)

    def _state(self, app: str, env: str, state: str):
        self.db.run("UPDATE deployment SET state=?, updated=? WHERE app=? AND env=?", state, now(), app, env)

    def control(self, actor: Actor, app: str, env: str, action: str) -> dict:
        self._env(env)
        actor.require("deploy-dev" if env == DEV else "promote", app)
        record = self._app(app)
        if action not in ("start", "stop", "restart"):
            raise DeployzError(f"Unbekannte Aktion '{action}'.", "start, stop oder restart", 404)
        lock = self.locks[app]
        if not lock.acquire(blocking=False):
            raise DeployzError("Für diese App läuft gerade ein Deploy.", "Kurz warten und erneut versuchen.", 409)
        try:
            deployment = self.db.one("SELECT * FROM deployment WHERE app=? AND env=?", app, env)
            if not deployment:
                raise DeployzError(f"'{app}' ist auf {env} nicht deployt.", "Zuerst ein Release anlegen.", 404)
            slot = deployment["slot"]
            if action == "stop":
                self.docker.compose(app, env, "stop")
            elif action == "start":
                self.docker.compose(app, env, "start")
            else:  # recreate, so that changed secrets take effect
                spec = specs.Spec.model_validate_json(deployment["compose"])
                release = self.db.one("SELECT * FROM release WHERE id=?", deployment["release_id"])
                self.docker.write(app, env, self._compose_for(record, env, slot, spec, release))
                self.docker.compose(app, env, "up", "--detach", "--force-recreate")
                self.docker.connect_proxy(app, env)
                self.write_route(app, env, slot, spec.web.port)
            self._state(app, env, "stopped" if action == "stop" else "running")
            self.forget_health(app, env)  # only the next check says something again
        finally:
            lock.release()
        self.db.event(actor.name, action, app, env)
        return {"app": app, "env": env, "containers": self.docker.status(app, env)}

    def logs(self, actor: Actor, app: str, env: str, lines: int = 200) -> str:
        self._env(env)
        actor.require("read", app)
        self._app(app)
        return self.mask(app, self.docker.logs(app, env, max(1, min(lines, 2000))))

    def events(self, actor: Actor, limit: int = 100) -> list[dict]:
        actor.require("read")
        limit = max(1, min(limit, 1000))
        if actor.app:
            return self.db.all("SELECT * FROM event WHERE app=? ORDER BY id DESC LIMIT ?", actor.app, limit)
        return self.db.all("SELECT * FROM event ORDER BY id DESC LIMIT ?", limit)
