import threading
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Request
from fastapi.exception_handlers import http_exception_handler
from fastapi.responses import JSONResponse, PlainTextResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from mcp.server.transport_security import TransportSecuritySettings
from starlette.exceptions import HTTPException as StarletteHTTPException
from pydantic import BaseModel

from . import __version__, auth, gitproxy, web
from .errors import DeployzError
from .mcp import bearer as bearer_of, create_mcp
from .service import SYSTEM, Service

bearer = HTTPBearer(auto_error=False)


class AppIn(BaseModel):
    name: str
    repo_url: str
    path: str = "."


class AppPatch(BaseModel):
    repo_url: str | None = None
    path: str | None = None
    auto_release: bool | None = None
    promotion: str | None = None
    daily_check: bool | None = None


class FindingPatch(BaseModel):
    status: str


class TelegramIn(BaseModel):
    token: str | None = None
    chat_id: str | None = None


class ReleaseIn(BaseModel):
    app: str
    ref: str


class PullIn(BaseModel):
    branch: str
    title: str
    description: str = ""


class MergeIn(BaseModel):
    sha: str


class SecretIn(BaseModel):
    name: str
    value: str


class TokenIn(BaseModel):
    name: str
    role: str
    app: str | None = None


def create_app(service: Service, worker: bool = True) -> FastAPI:
    stop = threading.Event()

    def work(kinds):
        while not stop.is_set():
            service.wakeup.clear()
            if not service.run_next_job(kinds):
                service.wakeup.wait(2)

    mcp = create_mcp(service)
    # No DNS rebinding check: nothing works without a valid token, and a browser never sends one on its own.
    mcp_app = mcp.streamable_http_app(
        stateless_http=True, json_response=True,
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False))

    def report():
        while not stop.wait(5):
            try:
                service.report_statuses()
            except Exception as error:
                service.db.event("deployz", "status_failed", None, str(error)[:300])

    def back_up_forgejo():  # own loop: a large archive must not hold up monitoring
        while True:
            try:
                service.move_old_backups()
            except OSError as error:  # e.g. disk full: nothing is lost, next attempt in the next round
                service.db.event("deployz", "backup_failed", None, f"Umzug alter Backups: {error}"[:300])
            if stop.wait(300):
                return
            service.daily_forgejo_backup()

    def send():
        while not stop.is_set():
            service.notify_wakeup.wait(30)  # also without a wake-up: retries
            service.notify_wakeup.clear()
            try:
                service.send_notifications()
            except Exception as error:
                service.db.event("deployz", "notify_failed", None, str(error)[:300])

    def watch():
        while not stop.wait(service.watch_interval):
            try:
                service.watch_once()
            except Exception as error:  # monitoring must never end silently
                service.db.event("deployz", "watch_failed", None, str(error)[:300])

    def poll():
        while not stop.wait(service.poll_interval):
            try:
                service.poll_tags()
                service.poll_pulls(SYSTEM)
                service.sync_issues()
            except Exception as error:  # the thread must never end silently
                service.db.event("deployz", "poll_failed", None, str(error)[:300])

    @asynccontextmanager
    async def lifespan(_):
        async with mcp.session_manager.run():
            if worker:
                service.recover()
                service.apply_proxy()
                # Tests take minutes and must not hold up deploys and rollbacks.
                for kinds in (("release", "promote", "rollback"), ("test", "walk")):
                    threading.Thread(target=work, args=(kinds,), daemon=True, name=f"deployz-{kinds[0]}").start()
                threading.Thread(target=poll, daemon=True, name="deployz-poller").start()
                threading.Thread(target=watch, daemon=True, name="deployz-watcher").start()
                threading.Thread(target=back_up_forgejo, daemon=True, name="deployz-backup").start()
                threading.Thread(target=report, daemon=True, name="deployz-report").start()
                threading.Thread(target=send, daemon=True, name="deployz-notify").start()
            yield
            stop.set()
            service.wakeup.set()
            service.notify_wakeup.set()

    # No redirects (e.g. for a trailing "/"): API clients often do not follow them.
    api = FastAPI(title="deployz", version=__version__, lifespan=lifespan, redirect_slashes=False)

    def error_body(request: Request, status: int, message: str, hint: str = ""):
        if request.url.path.startswith("/api/v1/status"):
            code = {401: "unauthorized", 403: "forbidden", 404: "not_found",
                    405: "method_not_allowed"}.get(status, "internal_error")
            return JSONResponse({"error": {"code": code, "message": message}}, status)
        return JSONResponse({"error": message, "hint": hint}, status)

    @api.exception_handler(DeployzError)
    def on_error(request: Request, error: DeployzError):
        return error_body(request, error.status, error.message, error.hint)

    @api.exception_handler(StarletteHTTPException)
    async def on_http_error(request: Request, error: StarletteHTTPException):
        if request.url.path.startswith("/api/v1/status"):
            return error_body(request, error.status_code, str(error.detail))
        return await http_exception_handler(request, error)

    @api.exception_handler(Exception)
    def on_crash(request: Request, _: Exception):
        return error_body(request, 500, "Interner Fehler.")

    def actor(credentials: HTTPAuthorizationCredentials | None = Depends(bearer)) -> auth.Actor:
        return auth.authenticate(service.db, credentials.credentials if credentials else "")

    Who = Depends(actor)

    @api.get("/health")
    def health():
        return {"status": "ok"}

    @api.get("/api/v1/apps")
    def list_apps(who=Who):
        return service.list_apps(who)

    @api.post("/api/v1/apps", status_code=201)
    def register_app(body: AppIn, who=Who):
        return service.register_app(who, body.name, body.repo_url, body.path)

    @api.get("/api/v1/apps/{app}")
    def get_app(app: str, who=Who):
        return service.get_app(who, app)

    @api.patch("/api/v1/apps/{app}")
    def update_app(app: str, body: AppPatch, who=Who):
        return service.update_app(who, app, **body.model_dump())

    @api.delete("/api/v1/apps/{app}", status_code=204)
    def remove_app(app: str, confirm: str = "", who=Who):
        service.remove_app(who, app, confirm)

    @api.post("/api/v1/apps/{app}/repo")
    def setup_repo(app: str, who=Who):
        return service.setup_repo(who, app)

    @api.get("/api/v1/apps/{app}/pulls")
    def list_pulls(app: str, who=Who):
        return service.list_pulls(who, app)

    @api.post("/api/v1/apps/{app}/pulls", status_code=201)
    def create_pull(app: str, body: PullIn, who=Who):
        return service.create_pull(who, app, body.branch, body.title, body.description)

    @api.get("/api/v1/apps/{app}/pulls/{number}")
    def show_pull(app: str, number: int, who=Who):
        return service.show_pull(who, app, number)

    @api.post("/api/v1/apps/{app}/pulls/{number}/merge")
    def merge_pull(app: str, number: int, body: MergeIn, who=Who):
        return service.merge_pull(who, app, number, body.sha)

    @api.get("/api/v1/apps/{app}/releases")
    def list_releases(app: str, who=Who):
        return service.list_releases(who, app)

    @api.post("/api/v1/releases", status_code=202)
    def create_release(body: ReleaseIn, who=Who):
        return service.create_release(who, body.app, body.ref)

    @api.get("/api/v1/releases/{release_id}")
    def get_release(release_id: int, who=Who):
        return service.get_release(who, release_id)

    @api.post("/api/v1/releases/{release_id}/promote", status_code=202)
    def promote(release_id: int, force: bool = False, who=Who):
        return service.promote(who, release_id, force)

    @api.post("/api/v1/releases/{release_id}/test", status_code=202)
    def run_test(release_id: int, who=Who):
        return service.run_test(who, release_id)

    @api.get("/api/v1/findings")
    def list_findings(app: str | None = None, status: str | None = None, who=Who):
        return service.list_findings(who, app, status)

    @api.patch("/api/v1/findings/{finding_id}")
    def triage_finding(finding_id: int, body: FindingPatch, who=Who):
        return service.triage_finding(who, finding_id, body.status)

    @api.get("/api/v1/notifications")
    def notifications(who=Who):
        who.require("read")
        return service.telegram_status()

    @api.put("/api/v1/notifications", status_code=204)
    def configure_notifications(body: TelegramIn, who=Who):
        service.configure_telegram(who, body.token, body.chat_id)

    @api.delete("/api/v1/notifications", status_code=204)
    def disable_notifications(who=Who):
        service.disable_telegram(who)

    @api.get("/api/v1/notifications/chats")
    def notification_chats(who=Who):
        return service.telegram_chats(who)

    @api.post("/api/v1/notifications/test", status_code=204)
    def test_notification(who=Who):
        service.test_telegram(who)

    @api.get("/api/v1/status/system")
    def status_system(who=Who):
        return service.status_system(who)

    @api.get("/api/v1/status/apps")
    def status_apps(who=Who):
        return service.status_apps(who)

    @api.get("/api/v1/system")
    def system(who=Who):
        who.require("read")
        return service.system_status()

    @api.get("/api/v1/runner")
    def runner(who=Who):
        who.require("read")
        return service.runner_status()

    @api.post("/api/v1/apps/{app}/{env}/rollback", status_code=202)
    def rollback(app: str, env: str, who=Who):
        return service.rollback(who, app, env)

    @api.post("/api/v1/apps/{app}/{env}/backup")
    def backup(app: str, env: str, who=Who):
        return service.backup(who, app, env)

    @api.get("/api/v1/certificate")
    def certificate(who=Who):
        who.require("read")
        return service.certificate_status()

    @api.get("/api/v1/jobs/{job_id}")
    def get_job(job_id: int, who=Who):
        return service.get_job(who, job_id)

    @api.get("/api/v1/apps/{app}/{env}/secrets")
    def read_secrets(app: str, env: str, who=Who):
        return service.read_secrets(who, app, env)

    @api.put("/api/v1/apps/{app}/{env}/secrets", status_code=204)
    def set_secret(app: str, env: str, body: SecretIn, who=Who):
        service.set_secret(who, app, env, body.name, body.value)

    @api.get("/api/v1/apps/{app}/{env}/logs", response_class=PlainTextResponse)
    def logs(app: str, env: str, lines: int = 200, who=Who):
        return service.logs(who, app, env, lines)

    @api.post("/api/v1/apps/{app}/{env}/{action}")
    def control(app: str, env: str, action: str, who=Who):
        return service.control(who, app, env, action)

    @api.get("/api/v1/events")
    def events(limit: int = 100, who=Who):
        return service.events(who, limit)

    @api.post("/api/v1/tokens", status_code=201)
    def create_token(body: TokenIn, who=Who):
        who.require("admin")
        if who.app:
            raise DeployzError("App-gebundene Tokens dürfen keine Tokens anlegen.", status=403)
        token = auth.create_token(service.db, body.name, body.role, body.app)
        service.db.event(who.name, "create_token", body.app, f"{body.name} ({body.role})")
        return {"name": body.name, "token": token}

    @api.delete("/api/v1/tokens/{name}", status_code=204)
    def delete_token(name: str, who=Who):
        who.require("admin")
        if who.app:
            raise DeployzError("App-gebundene Tokens dürfen keine Tokens löschen.", status=403)
        service.db.run("DELETE FROM token WHERE name=?", name)
        service.db.event(who.name, "delete_token", None, name)

    @api.middleware("http")
    async def mcp_needs_token(request: Request, call_next):
        if request.url.path.startswith("/mcp"):
            try:
                auth.authenticate(service.db, bearer_of(request.headers))
            except DeployzError as error:
                return JSONResponse({"error": error.message, "hint": error.hint}, error.status)
        return await call_next(request)

    gitproxy.mount(api, service)
    web.mount(api, service)
    api.router.routes.extend(mcp_app.routes)
    return api
