"""Git over HTTPS with the deployz token: /git/<app>.git, forwarded to the app's Git platform."""
import base64
import binascii

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import PlainTextResponse, StreamingResponse
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool

from . import auth
from .errors import DeployzError

ROLES = {"git-upload-pack": "read", "git-receive-pack": "deploy-dev"}  # fetch, push
PASS = ("content-type", "content-encoding", "accept", "git-protocol")


def _token(request: Request) -> str:
    """Password of the basic login (any user name) or bearer token."""
    kind, _, value = request.headers.get("authorization", "").partition(" ")
    if kind.lower() == "bearer":
        return value
    try:
        return base64.b64decode(value, validate=True).decode().partition(":")[2] if kind.lower() == "basic" else ""
    except (binascii.Error, UnicodeDecodeError):
        return ""


def mount(api: FastAPI, service):
    def target(request: Request, app: str, action: str) -> tuple[str, dict]:
        actor = auth.authenticate(service.db, _token(request))
        actor.require(ROLES[action], app)
        forge, project = service._forge_of(app)
        if action == "git-receive-pack" and request.method == "POST":
            service.db.event(actor.name, "git_push", app)
        basic = base64.b64encode(f"oauth2:{forge.token}".encode()).decode()
        headers = {k: v for k, v in request.headers.items() if k in PASS}
        return f"{forge.api}/{project}.git", {**headers, "Authorization": f"Basic {basic}"}

    async def forward(request: Request, app: str, action: str, path: str):
        try:
            if action not in ROLES:
                raise DeployzError("Nur Git über Smart HTTP.", status=403)
            base, headers = await run_in_threadpool(target, request, app, action)
        except DeployzError as error:
            # Git only asks for credentials after a 401 with this header.
            extra = {"WWW-Authenticate": 'Basic realm="deployz"'} if error.status == 401 else {}
            return PlainTextResponse(f"{error.message} {error.hint}".strip(), error.status, extra)
        client = httpx.AsyncClient(timeout=httpx.Timeout(600, connect=15))
        try:
            upstream = await client.send(
                client.build_request(request.method, base + path, headers=headers,
                                     content=request.stream() if request.method == "POST" else None), stream=True)
        except httpx.HTTPError:
            await client.aclose()
            return PlainTextResponse("Die Git-Plattform ist nicht erreichbar.", 502)

        async def close():
            await upstream.aclose()
            await client.aclose()

        if upstream.status_code != 200:  # do not pass on platform responses (including redirects)
            await close()
            return PlainTextResponse(f"Die Git-Plattform antwortet mit {upstream.status_code}.", 502)
        keep = {k: v for k, v in upstream.headers.items() if k in ("content-type", "content-encoding", "cache-control")}
        return StreamingResponse(upstream.aiter_raw(), 200, keep, background=BackgroundTask(close))

    @api.get("/git/{app}.git/info/refs", include_in_schema=False)
    async def refs(request: Request, app: str, service: str = ""):
        return await forward(request, app, service, f"/info/refs?service={service}")

    @api.post("/git/{app}.git/{action}", include_in_schema=False)
    async def pack(request: Request, app: str, action: str):
        return await forward(request, app, action, f"/{action}")
