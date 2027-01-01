"""Forgejo as a container next to deployz: set up, publish under the git host name, back up."""
import re
import secrets
import shutil
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

from . import config
from .db import now
from .errors import DeployzError
from .forge import Forgejo

OWNER, BOT, ORG = "deployz-admin", "deployz", "apps"
SCOPES = "write:repository,write:issue,write:organization,read:user"
KEEP_BACKUPS = 5


class BundledForgejo:
    """Mixin for Service."""

    forgejo_address = "http://forgejo:3000"

    def setup_forgejo(self, update: bool = False) -> dict:
        """Start Forgejo, create users, token and organization. Repeatable; existing parts stay."""
        domain = self.db.setting("base_domain")
        if not domain:
            raise DeployzError("Forgejo braucht eine Basisdomain.", "Zuerst 'deployz setup' mit Domain ausführen.")
        host = f"{config.GIT_HOST}.{domain}"
        if not self.db.setting("forgejo_internal"):
            if self.db.setting("forgejo_url"):
                raise DeployzError(f"Es ist schon ein anderes Forgejo eingetragen: {self.db.setting('forgejo_url')}.",
                                   status=409)
            cloudflare = self.cloudflare()
            if cloudflare and cloudflare.name_taken(host):
                raise DeployzError(f"'{host}' hat schon einen DNS-Eintrag.",
                                   "Den Eintrag entfernen; der Wildcard-Eintrag reicht.", 409)
        url = f"{'http' if self.db.setting('tls', 'off') == 'off' else 'https'}://{host}"
        self.docker.start_forgejo(url, update)
        self._wait_for_forgejo()
        users = [line.split()[1] for line in self.docker.forgejo("admin", "user", "list").splitlines()
                 if re.match(r"^\d+\s", line)]
        if BOT not in users:
            self.docker.forgejo("admin", "user", "create", "--username", BOT, "--random-password",
                                "--must-change-password=false", "--email", f"{BOT}@{domain}")
        password = None if OWNER in users else self._create_owner(domain)
        client = Forgejo(url, self.sealed_setting("forgejo_token") or "", self.forgejo_address)
        try:
            client.call("GET", "/user")
        except DeployzError:
            client = Forgejo(url, self._forgejo_token(BOT, f"deployz-{secrets.token_hex(4)}", SCOPES),
                             self.forgejo_address)
        if ORG not in [o["username"] for o in client.call("GET", "/user/orgs")]:
            raise DeployzError(f"Der Forgejo-Benutzer '{BOT}' gehört nicht zur Organisation '{ORG}'.",
                               f"In Forgejo '{ORG}' anlegen und '{BOT}' ins Team Owners aufnehmen.", 409)
        self.db.set_setting("forgejo_internal", self.forgejo_address)
        self.configure(forgejo_url=url, forgejo_token=client.token)
        self.db.event("deployz", "forgejo_ready", None, url)
        return {"url": url, "user": OWNER, "password": password, "organization": ORG}

    def _forgejo_token(self, user: str, name: str, scopes: str) -> str:
        return self.docker.forgejo("admin", "user", "generate-access-token", "--username", user, "--raw",
                                   "--token-name", name, "--scopes", scopes).strip().splitlines()[-1]

    def _create_owner(self, domain: str) -> str:
        """Account for the human plus the organization. deployz itself gets no admin rights there."""
        out = self.docker.forgejo("admin", "user", "create", "--username", OWNER, "--admin", "--random-password",
                                  "--random-password-length", "20", "--must-change-password=false",
                                  "--email", f"{OWNER}@{domain}")
        try:
            found = re.search(r"random password is '?([^'\s]+)'?", out)
            if not found:
                raise DeployzError("Forgejo hat kein Passwort ausgegeben.", "Nachsehen mit: docker logs deployz-forgejo", 502)
            password, name = found.group(1), f"setup-{secrets.token_hex(4)}"
            owner = Forgejo(self.forgejo_address, self._forgejo_token(OWNER, name, "write:organization"))
            try:
                owner.call("POST", "/orgs", {"username": ORG, "visibility": "private"})
                team = next(t for t in owner.call("GET", f"/orgs/{ORG}/teams") if t["name"] == "Owners")
                owner.call("PUT", f"/teams/{team['id']}/members/{BOT}")
            finally:  # the token was only needed for this
                owner.delete_token(OWNER, password, name)
            self.docker.forgejo("admin", "user", "must-change-password", OWNER)
            return password
        except Exception:  # otherwise the password would be lost; this way the next call starts over
            self.docker.forgejo("admin", "user", "delete", "--username", OWNER, "--purge")
            raise

    def _wait_for_forgejo(self, seconds: int = 60):
        probe, deadline = Forgejo(self.forgejo_address, ""), time.monotonic() + seconds
        while True:
            try:
                return probe.call("GET", "/version")
            except DeployzError as error:
                # With mandatory sign-in /version answers 401/403 as well: Forgejo is up then.
                if "antwortet mit 40" in error.message and "404" not in error.message:
                    return None
                if time.monotonic() > deadline:
                    raise DeployzError("Forgejo ist nicht erreichbar.",
                                       "Nachsehen mit: docker logs deployz-forgejo",
                                       502) from error
                time.sleep(1)

    def route_forgejo(self, domain: str, tls: str):
        url = self.db.setting("forgejo_url")
        if domain and url and self.db.setting("forgejo_internal"):
            # No internal route: apps and the test agent have no business on the Git platform.
            self.traefik.route("git", urlsplit(url).hostname, self.forgejo_address, domain, tls,
                               self.db.setting("lan_ranges"), internal_only=[])
        else:
            self.traefik.remove("git", internal=False)

    def restore_forgejo(self, archive: str) -> str | None:
        """Restore an archive. The current state is backed up first if it still exists."""
        root = self.backup_dir / "_forgejo"
        source = root / Path(archive).name
        if not source.is_file():
            raise DeployzError(f"Archiv '{archive}' gibt es nicht.",
                               "Vorhanden: " + (", ".join(sorted(p.name for p in root.glob("*gz"))) or "keins"), 404)
        kept = None
        if self.docker.forgejo_exists():
            kept = f"vorher-{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}.tgz"  # does not count as a daily backup
            self.docker.backup_forgejo(root / kept)
        self.docker.restore_forgejo(source)
        self.setup_forgejo()
        return kept

    def backup_forgejo(self) -> str:
        """All repositories plus the database in one archive; it contains credentials too."""
        root = self.backup_dir / "_forgejo"  # not a valid app name
        root.mkdir(parents=True, exist_ok=True, mode=0o700)
        name = f"{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}.tar.gz"
        self.docker.backup_forgejo(root / name)
        for old in sorted(root.glob("*.tar.gz"))[:-KEEP_BACKUPS]:
            old.unlink()
        return name

    def move_old_backups(self):
        """Until 0.9.0 backups were inside the data volume. Each file is complete at the new place before it goes."""
        old = self.data_dir / "backups"
        if old == self.backup_dir or not old.is_dir():
            return
        for source in sorted(p for p in old.rglob("*") if p.is_file()):
            target = self.backup_dir / source.relative_to(old)
            target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            part = target.with_name(f"{target.name}.part")
            try:
                shutil.copy2(source, part)
                part.replace(target)
            finally:
                part.unlink(missing_ok=True)
            source.unlink()
        shutil.rmtree(old)

    def daily_forgejo_backup(self):
        if not self.db.setting("forgejo_internal"):
            return
        last = self.db.setting("daily:_forgejo")
        if last and (datetime.now(timezone.utc) - datetime.fromisoformat(last)).total_seconds() < 86400:
            return
        self.db.set_setting("daily:_forgejo", now())
        try:
            self.backup_forgejo()
        except Exception as error:
            self.db.event("deployz", "backup_failed", None, f"Forgejo: {error}"[:300])
            self.notify("Forgejo", f"⚠️ Nächtliches Backup der Git-Plattform fehlgeschlagen.\n{error}"[:600])
