"""Findings: store, group, report as issues and close them again."""
import hashlib
import re

from .auth import Actor
from .db import now
from .deploy import PROD
from .errors import DeployzError
from .forge import FORGES, Forge, block

SEVERITIES = ["low", "medium", "high", "critical"]
STATUSES = ["open", "unconfirmed", "fixed", "ignored"]


def fingerprint(location: str, title: str) -> str:
    text = re.sub(r"\d+", "N", f"{location}|{title}".lower())
    return hashlib.sha256(re.sub(r"\s+", " ", text).encode()).hexdigest()[:16]


def issue_title(title: str) -> str:
    return f"[deployz] {title}".replace("@", "(at)")


class Findings:
    """Mixin for Service."""

    def forges(self) -> list[Forge]:
        """All configured Git platforms."""
        found = []
        for forge in FORGES:
            url, token = self.db.setting(f"{forge.kind}_url"), self.sealed_setting(f"{forge.kind}_token")
            if url and token:
                found.append(forge(url, token, self.db.setting(f"{forge.kind}_internal")))
        return found

    def forge_for(self, repo_url: str) -> Forge | None:
        return next((f for f in self.forges() if f.project(repo_url)), None)

    def relink_issues(self, app: str, repo_url: str):
        """After a repository moved: keep issue numbers only if the same issue exists there."""
        client = self.forge_for(repo_url)
        for row in self.db.all("SELECT * FROM finding WHERE app=? AND issue_iid IS NOT NULL", app):
            url = None
            if client:
                project = client.project(repo_url)
                try:
                    if client.issue_title(project, row["issue_iid"]) == issue_title(row["title"]):
                        separator = "/-/issues/" if client.kind == "gitlab" else "/issues/"
                        url = f"{client.url}/{project}{separator}{row['issue_iid']}"
                except DeployzError:
                    pass  # not moved along: open findings are reported again
            self.db.run("UPDATE finding SET issue_iid=?, issue_url=? WHERE id=?",
                        row["issue_iid"] if url else None, url, row["id"])

    def known_findings(self, app: str) -> list[dict]:
        rows = self.db.all("SELECT * FROM finding WHERE app=? AND source='test' AND status IN "
                           "('open','unconfirmed','ignored') ORDER BY id", app)
        fixed = self.db.all("SELECT * FROM finding WHERE app=? AND source='test' AND status='fixed' "
                            "ORDER BY updated DESC LIMIT 10", app)
        return rows + fixed

    def add_finding(self, app: str, release_id: int | None, env: str, source: str, data: dict,
                    status: str = "open") -> tuple[dict, bool]:
        """Creates a finding or increments a known one. Returns (finding, is_new)."""
        clean = {k: self.mask(app, str(data.get(k, ""))) for k in ("title", "location", "steps", "evidence")}
        clean["title"] = " ".join(clean["title"].split())[:200] or "Unbenannter Befund"
        mark = data.get("fingerprint") or fingerprint(clean["location"], clean["title"])
        existing = self.db.one("SELECT * FROM finding WHERE app=? AND fingerprint=? ORDER BY id DESC", app, mark)
        if existing and existing["status"] != "fixed":
            self.db.run("UPDATE finding SET count=count+1, updated=? WHERE id=?", now(), existing["id"])
            return existing, False
        if existing:
            self.set_finding_status(existing, status, "Der Fehler ist wieder aufgetreten.")
            self._notify_finding(app, env, status, existing["severity"], existing["title"])
            return self.db.one("SELECT * FROM finding WHERE id=?", existing["id"]), True
        row_id = self.db.run(
            "INSERT INTO finding (app, release_id, env, source, fingerprint, title, severity, location, steps, "
            "evidence, status, count, created, updated) VALUES (?,?,?,?,?,?,?,?,?,?,?,1,?,?)",
            app, release_id, env, source, mark, clean["title"], data["severity"], clean["location"],
            clean["steps"][:5000], clean["evidence"][:5000], status, now(), now())
        self._notify_finding(app, env, status, data["severity"], clean["title"])
        return self.db.one("SELECT * FROM finding WHERE id=?", row_id), True

    def _notify_finding(self, app: str, env: str, status: str, severity: str, title: str):
        if env == PROD and status == "open":
            self.notify(app, f"⚠️ {app} (PROD): {title}\nSchwere: {severity}")

    def set_finding_status(self, finding: dict, status: str, note: str):
        self.db.run("UPDATE finding SET status=?, updated=? WHERE id=?", status, now(), finding["id"])
        repo_url = self._app(finding["app"])["repo_url"]
        client = self.forge_for(repo_url)
        if not (client and finding["issue_iid"]):
            return
        project = client.project(repo_url)
        try:
            client.comment(project, finding["issue_iid"], f"deployz: {note}")
            client.set_open(project, finding["issue_iid"], status not in ("fixed", "ignored"))
        except DeployzError as error:
            self.db.event("deployz", "issue_failed", finding["app"], error.message)

    def sync_issues(self):
        """Report open, confirmed findings without an issue. If the platform fails, try again later."""
        with self.issue_lock:  # poller, watcher and tests call this: otherwise duplicate issues
            self._sync_issues()

    def _sync_issues(self):
        for row in self.db.all("SELECT f.*, a.repo_url, r.ref, r.sha FROM finding f JOIN app a ON a.name=f.app "
                               "LEFT JOIN release r ON r.id=f.release_id "
                               "WHERE f.status='open' AND f.issue_iid IS NULL"):
            client = self.forge_for(row["repo_url"])
            if not client:
                continue
            project = client.project(row["repo_url"])
            where = "PROD-Überwachung" if row["source"] == "watch" else f"Test auf {row['env'].upper()}"
            version = f"{row['ref']} ({row['sha'][:12]})" if row["sha"] else "unbekannt"
            text = (f"Automatisch gemeldet von deployz: {where}, Version `{version}`, "
                    f"Schwere **{row['severity']}**.\n\n**Stelle**\n{block(row['location'])}\n\n"
                    f"**Schritte**\n{block(row['steps'])}\n\n**Beleg**\n{block(row['evidence'])}")
            try:
                issue = client.create_issue(project, issue_title(row["title"]), text)
            except DeployzError as error:
                self.db.event("deployz", "issue_failed", row["app"], error.message)
                continue  # a project without issues must not block the others
            self.db.run("UPDATE finding SET issue_iid=?, issue_url=? WHERE id=?",
                        issue["number"], issue["url"], row["id"])

    def list_findings(self, actor: Actor, app: str | None = None, status: str | None = None) -> list[dict]:
        actor.require("read", app)
        app = app or actor.app
        return self.db.all("SELECT * FROM finding WHERE (? IS NULL OR app=?) AND (? IS NULL OR status=?) "
                           "ORDER BY id DESC LIMIT 500", app, app, status, status)

    def triage_finding(self, actor: Actor, finding_id: int, status: str) -> dict:
        finding = self.db.one("SELECT * FROM finding WHERE id=?", finding_id)
        actor.require("deploy-dev", finding["app"] if finding else None)
        if not finding:
            raise DeployzError(f"Befund {finding_id} gibt es nicht.", status=404)
        if status not in STATUSES:
            raise DeployzError(f"Status ist einer von: {', '.join(STATUSES)}.")
        # Dismissing a blocking defect also decides about PROD.
        if status == "ignored":
            actor.require("promote", finding["app"])
        self.set_finding_status(finding, status, f"Status durch {actor.name} auf '{status}' gesetzt.")
        self.db.event(actor.name, "triage_finding", finding["app"], f"{finding_id} -> {status}")
        self.sync_issues()
        return self.db.one("SELECT * FROM finding WHERE id=?", finding_id)
