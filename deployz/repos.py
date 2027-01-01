"""Repositories and pull requests for agents: a deployz token is enough, no account on the Git platform needed."""
import re
import time

from . import config
from .auth import Actor
from .bundled import ORG
from .errors import DeployzError
from .forge import Forge, Forgejo


class Repos:
    """Mixin for Service."""

    def _forge_of(self, app: str) -> tuple[Forge, str]:
        repo_url = self._app(app)["repo_url"]
        forge = self.forge_for(repo_url)
        if not forge:
            raise DeployzError(f"Das Repo von '{app}' liegt auf keiner eingerichteten Git-Plattform.", status=409)
        return forge, forge.project(repo_url)

    def clone_url(self, app: str) -> str | None:
        domain = self.db.setting("base_domain")
        scheme = "http" if self.db.setting("tls", "off") == "off" else "https"
        return f"{scheme}://{config.DASHBOARD_HOST}.{domain}/git/{app}.git" if domain else None

    def setup_repo(self, actor: Actor, app: str) -> dict:
        """Create the repository in the organization, protect the production branch and point the app to it.

        If the app still lives on another platform, its repository is copied and compared first.
        """
        actor.require("admin", app)
        forge = next((f for f in self.forges() if isinstance(f, Forgejo) and f.internal), None)
        if not forge:
            raise DeployzError("Das mitgelieferte Forgejo ist nicht eingerichtet.", "Siehe docs/FORGEJO.md.", 409)
        self._check_name(app)
        known = self.db.one("SELECT repo_url FROM app WHERE name=?", app)
        url = f"{forge.url}/{ORG}/{app}.git"
        moved = bool(known and known["repo_url"] != url)
        if moved:
            self._copy_repo(forge, app, known["repo_url"], url)
        created = forge.ensure_repo(ORG, app)
        if not known:
            self.register_app(actor, app, url)
            self.db.set_setting(f"pullset:{app}", [])
            if created:  # empty repository: even the first tag is new, also before the first poll
                self.db.set_setting(f"tagset:{app}", [])
        elif moved:
            self.update_app(actor, app, repo_url=url)
        self.db.event(actor.name, "setup_repo", app, url)
        return {"app": app, "created": created, "moved": moved, "repo_url": url, "clone_url": self.clone_url(app)}

    def _copy_repo(self, forge: Forgejo, app: str, old: str, new: str):
        source, copied = self.forge_for(old), False
        if app not in forge._repo_names(ORG):
            if not source:  # putting an empty repository in place of the existing one would lose data
                raise DeployzError(f"'{app}' liegt unter {old}, dafür ist kein Zugang eingerichtet.",
                                   f"Das Repo in Forgejo nach '{ORG}' migrieren, dann erneut aufrufen.", 409)
            forge.migrate(source, old, ORG, app)
            copied = True
        try:
            before = self.git().refs(old)
        except DeployzError:
            if copied:
                raise
            return  # migrated by hand and the old platform is already gone: nothing to compare
        after = self.git().refs(new)
        missing = [ref for ref, sha in before.items() if after.get(ref) != sha]
        if missing:
            raise DeployzError(f"Die Kopie von '{app}' in Forgejo ist nicht auf dem Stand des Originals "
                               f"({len(missing)} Abweichungen, z. B. {missing[0]}). Die App bleibt, wo sie ist.",
                               f"{new.removesuffix('.git')} löschen und erneut aufrufen.", 409)

    def apps_elsewhere(self) -> list[str]:
        """Apps whose repository is not in the bundled Forgejo yet."""
        forge = next((f for f in self.forges() if f.internal), None)
        return [a["name"] for a in self.db.all("SELECT name, repo_url FROM app ORDER BY name")
                if forge and not forge.project(a["repo_url"])]

    def list_pulls(self, actor: Actor, app: str) -> list[dict]:
        actor.require("read", app)
        forge, project = self._forge_of(app)
        return forge.open_pulls(project)

    def create_pull(self, actor: Actor, app: str, branch: str, title: str, description: str = "") -> dict:
        actor.require("deploy-dev", app)
        forge, project = self._forge_of(app)
        if self.db.setting(f"pullset:{app}") is None:  # never polled yet: this one must not count as already known
            self.db.set_setting(f"pullset:{app}", [])
        pull = forge.create_pull(project, branch, title, f"{description}\n\nErstellt von {actor.name} über deployz.")
        self.db.event(actor.name, "create_pull", app, f"#{pull['number']} {title}"[:300])
        return pull

    def show_pull(self, actor: Actor, app: str, number: int) -> dict:
        actor.require("read", app)
        forge, project = self._forge_of(app)
        return forge.show_pull(project, number)

    def merge_pull(self, actor: Actor, app: str, number: int, sha: str) -> dict:
        """Only the reviewed state and only with a green result from deployz."""
        actor.require("deploy-dev", app)
        forge, project = self._forge_of(app)
        pull = forge.show_pull(project, number)
        if pull["state"] != "open":
            raise DeployzError(f"#{number} ist nicht offen ({pull['state']}).", status=409)
        if not re.fullmatch(r"[0-9a-f]{40}", sha) or pull["sha"] != sha:
            raise DeployzError(f"#{number} hat inzwischen einen anderen Stand.", "Erneut ansehen, dann mergen.", 409)
        if not pull["check"] or pull["check"]["state"] != "success":
            text = pull["check"]["text"] if pull["check"] else "noch kein Ergebnis"
            raise DeployzError(f"#{number} ist nicht grün: {text}.", "Warten oder den Fehler beheben und pushen.", 409)
        if pull["conflicts"]:
            raise DeployzError(f"#{number} hat Konflikte mit {config.PROD_BRANCH}.",
                               f"{config.PROD_BRANCH} in den Branch mergen und pushen.", 409)
        for attempt in range(5):
            try:
                forge.merge_pull(project, number, sha)
                break
            except DeployzError as error:  # Forgejo checks mergeability with a delay and answers 405 until then
                if "405" not in error.message or attempt == 4:
                    raise
                time.sleep(1)
        self.db.event(actor.name, "merge_pull", app, f"#{number} {sha[:8]}")
        return {"merged": number, "sha": sha}
