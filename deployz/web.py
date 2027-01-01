"""Dashboard for humans: server-side HTML on the same service layer as REST and MCP."""
import hashlib
import hmac
import os
import secrets
import socket
import time
import urllib.parse
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, RedirectResponse
from jinja2 import Environment, FileSystemLoader

from . import auth
from .deploy import DEV, PROD
from .errors import DeployzError
from .findings import SEVERITIES
from .service import Service
from .watcher import age

SESSION_SECONDS = 12 * 3600
TABS = ("overview", "releases", "findings", "jobs", "secrets", "settings")
VIEW_ENVS = (PROD, DEV)  # display: PROD first
TEMPLATES = Environment(loader=FileSystemLoader(Path(__file__).parent / "templates"), autoescape=True)
HEADERS = {
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; "
                               "frame-ancestors 'none'; base-uri 'none'",
    "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer", "Cache-Control": "no-store",
}


def ago(stamp: str) -> str:
    seconds = age(stamp).total_seconds()
    if seconds < 60:
        return "gerade eben"
    if seconds < 3600:
        return f"vor {int(seconds // 60)} Min."
    if seconds < 86400:
        return f"vor {int(seconds // 3600)} Std."
    days = int(seconds // 86400)
    if days <= 30:
        return "vor 1 Tag" if days == 1 else f"vor {days} Tagen"
    return f"{stamp[8:10]}.{stamp[5:7]}.{stamp[:4]}"


def took(job: dict) -> str:
    """Time from queueing to the end, empty while the job is not finished."""
    if not job["finished"]:
        return ""
    seconds = max(0, int((age(job["created"]) - age(job["finished"])).total_seconds() + 0.5))
    return f"{seconds} s" if seconds < 60 else f"{seconds // 60} Min. {seconds % 60} s"


TEMPLATES.filters.update(ago=ago, took=took)


def pipeline(release: dict, last: dict[str, dict]) -> list[dict]:
    """Build → DEV → Test → PROD for one release. last: latest job per kind (release, test, promote)."""
    status, test, promote = release["status"], last.get("test"), last.get("promote")
    active = {"queued": ("run", "wartet"), "running": ("run", "läuft")}
    done, todo, fail = ("done", "fertig"), ("wait", "offen"), ("fail", "Fehler")

    if status == "failed":
        build, dev = (done, fail) if last.get("release", {}).get("built") else (fail, todo)
    else:
        build, dev = {"queued": (active["queued"], todo), "building": (active["running"], todo),
                      "dev_deploy": (done, active["running"])}.get(status, (done, done))

    if status in ("queued", "building", "dev_deploy", "failed"):
        check = todo
    elif not test:
        check = todo if status in ("testing", "ready") else ("skip", "ohne Test")
    elif test["status"] in active:
        check = active[test["status"]]
    elif test["status"] == "failed":
        check = ("fail", "abgebrochen")
    else:
        check = ("done", "bestanden") if test["passed"] else fail

    if release.get("dev_only") and status not in ("queued", "building", "dev_deploy", "failed"):
        prod = ("skip", "nur DEV")
    elif promote and promote["status"] in active:
        prod = active[promote["status"]]
    elif status == "rolled_back":
        prod = fail if promote and promote["status"] == "failed" else ("fail", "zurück")
    else:
        prod = {"live": ("done", "live"), "superseded": ("done", "abgelöst")}.get(status, todo)
    return [{"name": name, "state": state, "label": label} for name, (state, label) in
            zip(("Build", "DEV", "Test", "PROD"), (build, dev, check, prod))]


def by_severity(findings: list[dict]) -> list[dict]:
    return sorted(findings, key=lambda f: (-SEVERITIES.index(f["severity"]), f["status"] != "open", -f["id"]))


def hash_password(password: str, salt: bytes | None = None) -> str:
    salt = salt or os.urandom(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1)
    return f"{salt.hex()}:{digest.hex()}"


def set_password(service: Service, password: str):
    if len(password) < 10:
        raise DeployzError("Das Passwort braucht mindestens 10 Zeichen.")
    service.db.set_setting("password", hash_password(password))


def check_password(service: Service, password: str) -> bool:
    stored = service.db.setting("password")
    if not stored:
        return False
    return hmac.compare_digest(stored, hash_password(password, bytes.fromhex(stored.split(":")[0])))


def mount(api: FastAPI, service: Service):
    sessions: dict[str, dict] = {}
    failures: dict[str, list[float]] = {}

    def client_of(request: Request) -> str:
        """Behind Traefik the forwarded address counts, otherwise that of the connection."""
        peer = request.client.host if request.client else ""
        forwarded = request.headers.get("x-forwarded-for")
        try:
            if forwarded and peer == socket.gethostbyname(service.proxy_host):
                return forwarded.split(",")[-1].strip()
        except OSError:
            pass
        return peer

    def session_of(request: Request) -> dict | None:
        secure = request.headers.get("x-forwarded-proto") == "https"
        session = sessions.get(request.cookies.get("__Host-dz" if secure else "dz", ""))
        return session if session and session["until"] > time.time() else None

    def page(name: str, status: int = 200, **context) -> HTMLResponse:
        return HTMLResponse(TEMPLATES.get_template(name).render(**context), status, HEADERS)

    def nav_apps() -> list[dict]:
        return service.db.all("SELECT a.name, d.state FROM app a LEFT JOIN deployment d "
                              "ON d.app=a.name AND d.env='prod' ORDER BY a.name")

    def with_pipeline(app: str, releases: list[dict]) -> list[dict]:
        """Adds steps (pipeline), shown (more precise than status) and test_active."""
        last: dict[int, dict] = {}
        for job in service.db.all(
                "SELECT release_id, kind, status, instr(log, char(10) || '== dev_deploy') > 0 AS built, "
                "instr(log, char(10) || '== ready') > 0 AS passed FROM job WHERE id IN (SELECT MAX(id) FROM job "
                "WHERE app=? AND kind IN ('release','test','promote') GROUP BY release_id, kind)", app):
            last.setdefault(job["release_id"], {})[job["kind"]] = job
        for release in releases:
            jobs = last.get(release["id"], {})
            test = jobs.get("test")
            release["steps"] = pipeline(release, jobs)
            release["test_active"] = bool(test and test["status"] in ("queued", "running"))
            release["shown"] = release["status"]
            if release["status"] == "ready" and release["dev_only"]:
                release["shown"] = "dev_ready"
            if release["status"] == "testing" and not release["test_active"]:
                release["shown"] = "test_failed" if release["error"] else "untested"
        return releases

    def view(request: Request, name: str, build) -> HTMLResponse | RedirectResponse:
        session = session_of(request)
        if not session:
            return RedirectResponse("/login", 303)
        who = auth.Actor("dashboard", "admin")
        try:
            context = build(who)
        except DeployzError as error:
            return page("error.html", error.status, error=error, csrf=session["csrf"], nav_apps=nav_apps())
        return page(name, csrf=session["csrf"], nav_apps=nav_apps(), message=request.query_params.get("m", ""),
                    problem=request.query_params.get("e", ""), **context)

    async def form(request: Request) -> dict[str, str]:
        body = (await request.body()).decode()
        return {k: v[0] for k, v in urllib.parse.parse_qs(body, keep_blank_values=True).items()}

    @api.get("/login", include_in_schema=False)
    def login_page():
        return page("login.html", configured=bool(service.db.setting("password")))

    @api.post("/login", include_in_schema=False)
    async def login(request: Request):
        now = time.time()
        client = client_of(request)
        recent = failures[client] = [t for t in failures.get(client, []) if now - t < 60]
        if len(recent) >= 5:
            return page("login.html", 429, configured=True, problem="Zu viele Versuche, bitte eine Minute warten.")
        data = await form(request)
        if not check_password(service, data.get("password", "")):
            recent.append(now)
            return page("login.html", 401, configured=bool(service.db.setting("password")), problem="Falsches Passwort.")
        sid = secrets.token_urlsafe(32)
        sessions[sid] = {"csrf": secrets.token_urlsafe(32), "until": now + SESSION_SECONDS}
        secure = request.headers.get("x-forwarded-proto") == "https"
        response = RedirectResponse("/", 303)
        response.set_cookie("__Host-dz" if secure else "dz", sid, httponly=True, samesite="strict", secure=secure)
        service.db.event("dashboard", "login")
        return response

    @api.get("/", include_in_schema=False)
    def overview(request: Request):
        def build(who):
            apps = service.list_apps(who)
            for app in apps:
                app["env"] = {d["env"]: d for d in app["deployments"]}
                found = by_severity(service.list_findings(who, app["name"], "open"))
                app["open"], app["worst"] = len(found), found[0]["severity"] if found else ""
                app["worst_count"] = sum(f["severity"] == app["worst"] for f in found)
                app["unconfirmed"] = len(service.list_findings(who, app["name"], "unconfirmed"))
                app["job"] = service.db.one("SELECT * FROM job WHERE app=? AND status IN ('queued','running') "
                                            "ORDER BY status DESC, id", app["name"])
                latest = with_pipeline(app["name"], service.list_releases(who, app["name"])[:1])
                app["latest"] = latest[0] if latest else None
            return {"apps": apps, "envs": VIEW_ENVS, "system": service.system_status()}
        return view(request, "overview.html", build)

    @api.get("/ui/apps/{name}", include_in_schema=False)
    def app_page(request: Request, name: str):
        def build(who):
            app = service.get_app(who, name)
            forge = service.forge_for(app["repo_url"])
            releases = with_pipeline(name, service.list_releases(who, name)[:20])
            columns = ("SELECT j.id, j.kind, j.env, j.release_id, j.status, j.error, j.created, j.finished, r.ref "
                       "FROM job j LEFT JOIN release r ON r.id=j.release_id WHERE j.app=? ")
            jobs = service.db.all(columns + "ORDER BY j.id DESC LIMIT 30", name)
            active = service.db.all(columns + "AND j.status IN ('queued','running') ORDER BY j.status DESC, j.id", name)
            env = {d["env"]: d for d in app["deployments"]}
            for release, older in zip(releases, releases[1:] + [None]):
                release["diff"] = (forge.compare_url(forge.project(app["repo_url"]), older["sha"], release["sha"])
                                   if forge and older else "")
                release["on"] = [e for e in VIEW_ENVS if e in env and env[e]["release_id"] == release["id"]]
            for e, deployment in env.items():
                try:
                    deployment["previous"] = service.rollback_target(name, e)["ref"]
                except DeployzError:
                    deployment["previous"] = ""
            findings = service.list_findings(who, name)
            tab = request.query_params.get("tab")
            tab = tab if tab in TABS else "overview"
            # Plain text only for the signed-in dashboard session and only in the secrets tab.
            values = {e: service._secrets(name, e) for e in VIEW_ENVS} if tab == "secrets" else {}
            return {"values": values, "app": app, "tab": tab, "envs": VIEW_ENVS, "env": env, "releases": releases, "jobs": jobs,
                    "active": active, "prod_busy": any(j["kind"] in ("promote", "rollback") for j in active),
                    "todo": by_severity([f for f in findings if f["status"] in ("open", "unconfirmed")]),
                    "closed": [f for f in findings if f["status"] not in ("open", "unconfirmed")][:50],
                    "refresh": 5 if tab == "jobs" and active else 0}
        return view(request, "app.html", build)

    @api.get("/ui/apps/{name}/logs/{env}", include_in_schema=False)
    def logs_page(request: Request, name: str, env: str):
        paused = request.query_params.get("pause") == "1"
        return view(request, "log.html", lambda who: {
            "title": f"Logs {env.upper()}", "app_name": name, "env": env, "envs": VIEW_ENVS, "paused": paused,
            "back": f"/ui/apps/{name}", "refresh": 0 if paused else 5, "text": service.logs(who, name, env, 300)})

    @api.get("/ui/jobs/{job_id}", include_in_schema=False)
    def job_page(request: Request, job_id: int):
        def build(who):
            job = service.get_job(who, job_id)
            release = service.db.one("SELECT ref FROM release WHERE id=?", job["release_id"])
            return {"title": f"Job {job_id}", "app_name": job["app"], "job": job, "ref": release["ref"] if release else "",
                    "back": f"/ui/apps/{job['app']}?tab=jobs",
                    "refresh": 3 if job["status"] in ("queued", "running") else 0, "text": job["log"]}
        return view(request, "log.html", build)

    @api.get("/ui/activity", include_in_schema=False)
    def activity(request: Request):
        return view(request, "activity.html", lambda who: {"events": service.events(who, 200)})

    def system_context(who):
        return {"system": service.system_status(), "telegram": service.telegram_status(),
                "tokens": service.db.all("SELECT name, role, app, created FROM token ORDER BY name")}

    @api.get("/ui/system", include_in_schema=False)
    def system(request: Request):
        return view(request, "system.html", system_context)

    # ---- Actions: one endpoint, each action calls exactly one service method

    def act(who, action: str, d: dict):
        app, env = d.get("app", ""), d.get("env", "")
        if action == "register":
            service.register_app(who, d["name"], d["repo_url"], d.get("path") or ".")
            return f"/ui/apps/{d['name']}", "App registriert."
        if action == "release":
            result = service.create_release(who, app, d["ref"])
            return f"/ui/apps/{app}", "Release eingereiht." if result["created_new"] else "Dieses Commit gibt es schon."
        if action == "test":
            service.run_test(who, int(d["release"]))
            return f"/ui/apps/{app}", "Test eingereiht."
        if action == "promote":
            service.promote(who, int(d["release"]), d.get("force") == "1")
            return f"/ui/apps/{app}", "Promotion eingereiht."
        if action == "rollback":
            service.rollback(who, app, env)
            return f"/ui/apps/{app}", "Rollback eingereiht."
        if action in ("start", "stop", "restart"):
            service.control(who, app, env, action)
            done = {"start": "gestartet", "stop": "gestoppt", "restart": "neu gestartet"}[action]
            return f"/ui/apps/{app}", f"{env.upper()} {done}."
        if action == "backup":
            result = service.backup(who, app, env)
            return f"/ui/apps/{app}", "Backup erstellt." if result["backup"] else "Keine Volumes zu sichern."
        if action == "secret":
            service.set_secret(who, app, env, d["name"], d.get("value", ""))
            return f"/ui/apps/{app}", "Secret gespeichert. Ein Neustart übernimmt es."
        if action == "triage":
            service.triage_finding(who, int(d["finding"]), d["status"])
            return f"/ui/apps/{app}", "Befund aktualisiert."
        if action == "settings":
            service.update_app(who, app, d.get("repo_url") or None, d.get("path") or None,
                               d.get("auto_release") == "1", d.get("promotion"), d.get("daily_check") == "1")
            return f"/ui/apps/{app}", "Einstellungen gespeichert."
        if action == "remove":
            service.remove_app(who, app, d.get("confirm", ""))
            return "/", "App gelöscht."
        if action == "token":
            token = auth.create_token(service.db, d["name"], d["role"], d.get("app") or None)
            service.db.event(who.name, "create_token", d.get("app") or None, f"{d['name']} ({d['role']})")
            return "/ui/system", token
        if action == "delete_token":
            service.db.run("DELETE FROM token WHERE name=?", d["name"])
            service.db.event(who.name, "delete_token", None, d["name"])
            return "/ui/system", "Token gelöscht."
        if action == "telegram":
            service.configure_telegram(who, d.get("bot_token"), d.get("chat_id"))
            return "/ui/system", "Telegram gespeichert."
        if action == "telegram_test":
            service.test_telegram(who)
            return "/ui/system", "Testnachricht gesendet."
        if action == "telegram_chats":
            chats = service.telegram_chats(who)
            if not chats:
                return "/ui/system", "Kein Chat gefunden. Schreib dem Bot eine Nachricht und suche erneut."
            found = ", ".join(f"{c['id']} ({c['name']})" for c in chats[:10])
            return "/ui/system", f"Gefundene Chats: {found}. Die passende ID eintragen und speichern."
        if action == "telegram_off":
            service.disable_telegram(who)
            return "/ui/system", "Telegram abgeschaltet."
        raise DeployzError("Unbekannte Aktion.", status=404)

    @api.post("/ui/action", include_in_schema=False)
    async def action(request: Request):
        session = session_of(request)
        if not session:
            return RedirectResponse("/login", 303)
        data = await form(request)
        # Own CSRF token: browsers treat apps on sibling subdomains as "same site".
        if not hmac.compare_digest(data.get("csrf", "").encode(), session["csrf"].encode()):
            return page("error.html", 403, error=DeployzError("Formular abgelaufen.", "Seite neu laden."))
        who = auth.Actor("dashboard", "admin")
        target = f"/ui/apps/{data['app']}" if data.get("app") else "/"
        if data.get("action") in ("token", "delete_token") or data.get("action", "").startswith("telegram"):
            target = "/ui/system"
        tab = data.get("tab")

        def back(key: str, text: str) -> RedirectResponse:
            """Back to the tab the action came from."""
            suffix = f"&tab={tab}" if tab in TABS and target.startswith("/ui/apps/") else ""
            return RedirectResponse(f"{target}?{key}={urllib.parse.quote(text)}{suffix}", 303)

        try:
            target, message = await run_in_threadpool(act, who, data.get("action", ""), data)
        except (DeployzError, KeyError, ValueError) as error:
            text = f"{error.message} {error.hint}" if isinstance(error, DeployzError) else f"Eingabe fehlt: {error}"
            return back("e", text)
        if data["action"] == "token":  # never put this into a URL
            return page("system.html", csrf=session["csrf"], nav_apps=nav_apps(), new_token=message,
                        **system_context(who))
        return back("m", message)
