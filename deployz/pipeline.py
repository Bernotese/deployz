"""Deploy pull requests to DEV and report the result as a status on the commit."""
from . import config
from .auth import Actor
from .deploy import DEV
from .errors import DeployzError

MAX_TRIES = 5
# One text for all steps in between: GitLab rejects "pending" after "pending".
RUNNING = ("pending", "Wird gebaut und auf DEV getestet")
TEXTS = {
    "queued": RUNNING, "building": RUNNING, "dev_deploy": RUNNING, "testing": RUNNING,
    "ready": ("success", "Auf DEV getestet"),
    "blocked": ("failure", "Der Test auf DEV hat Fehler gefunden"),
    "failed": ("failure", "Build, Tests oder Start fehlgeschlagen"),
}


class Pipeline:
    """Mixin for Service."""

    def poll_pulls(self, actor: Actor):
        """Deploy new states of open pull requests. On the first run existing ones count as known."""
        for app in self.db.all("SELECT * FROM app WHERE auto_release=1"):
            forge, key = self.forge_for(app["repo_url"]), f"pullset:{app['name']}"
            if not forge:
                continue
            seen = self.db.setting(key)
            try:
                pulls = forge.pulls(forge.project(app["repo_url"]))
            except Exception as error:  # one platform or app must not hold up the others
                self._poll_failed(app["name"], error)
                if seen is None:
                    # E.g. a repository that is still empty: whatever appears later is new. Otherwise the
                    # first pull request would never be tested.
                    self.db.set_setting(key, [])
                continue
            known = []
            for pull in pulls:
                try:
                    if seen is not None and pull["sha"] not in seen:
                        self.create_release(actor, app["name"], pull["sha"], label=pull["branch"])
                        self._drop_outdated(app["name"], pull)
                    known.append(pull["sha"])
                except Exception as error:  # try again next time, the others continue
                    self._poll_failed(app["name"], error)
            self.db.set_setting(key, known)

    def _poll_failed(self, app: str, error: Exception):
        self.db.event("deployz", "poll_failed", app, self.mask(app, str(error))[:300])

    def _drop_outdated(self, app: str, pull: dict):
        """Do not build older queued states of the same branch any more."""
        with self.claim_lock:
            rows = self.db.all("SELECT j.id, j.release_id FROM job j JOIN release r ON r.id=j.release_id WHERE j.app=? "
                               "AND j.kind='release' AND j.status='queued' AND r.ref=? AND r.sha!=?",
                               app, pull["branch"], pull["sha"])
            for row in rows:
                self._finish({"id": row["id"], "kind": "release", "app": app, "release_id": row["release_id"],
                              "env": DEV}, "failed", "Durch einen neueren Stand des Branches ersetzt.")

    def _commit_status(self, release: dict) -> tuple[str, str] | None:
        status = release["status"]
        if status == "testing" and release["error"]:
            return "failure", "Testlauf abgebrochen, bitte neu starten"
        if status == "testing" and not self.runner:
            return "success", "Auf DEV ausgerollt, ohne Agententest"
        return TEXTS.get(status)  # PROD states do not change the test result

    def report_statuses(self):
        """Report changed results. If that fails, retry on the next run (at most MAX_TRIES)."""
        with self.report_lock:
            for release in self.db.all("SELECT r.*, a.repo_url FROM release r JOIN app a ON a.name=r.app "
                                       "WHERE r.reported IS NOT 'skip' ORDER BY r.id DESC LIMIT 50"):
                wanted, forge = self._commit_status(release), self.forge_for(release["repo_url"])
                if not (wanted and forge) or release["reported"] == wanted[1]:
                    continue
                key = (release["id"], wanted[1])
                if self.report_tries.get(key, 0) >= MAX_TRIES:
                    continue
                domain = self.db.setting("base_domain")
                scheme = "http" if self.db.setting("tls", "off") == "off" else "https"
                url = f"{scheme}://{config.DASHBOARD_HOST}.{domain}/ui/apps/{release['app']}?tab=releases" if domain else None
                try:
                    forge.set_status(forge.project(release["repo_url"]), release["sha"], *wanted, url)
                except DeployzError as error:
                    self.report_tries[key] = self.report_tries.get(key, 0) + 1
                    if self.report_tries[key] == MAX_TRIES:
                        self.db.event("deployz", "status_failed", release["app"], error.message[:300])
                    continue
                self.db.run("UPDATE release SET reported=? WHERE id=?", wanted[1], release["id"])
