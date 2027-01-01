import hashlib
import secrets
from dataclasses import dataclass

from .db import DB, now
from .errors import DeployzError

# "status" may only see the status API (/api/v1/status/…): no logs, findings or settings.
ROLES = ["status", "read", "deploy-dev", "promote", "admin"]


@dataclass(frozen=True)
class Actor:
    name: str
    role: str
    app: str | None = None

    def require(self, role: str, app: str | None = None):
        """Checks role and app binding. app=None means the action spans all apps."""
        if ROLES.index(self.role) < ROLES.index(role):
            raise DeployzError(f"Token '{self.name}' hat die Rolle '{self.role}'.",
                               f"Diese Aktion braucht '{role}'.", 403)
        if self.app and app != self.app and not (app is None and role in ("status", "read")):
            raise DeployzError(f"Token '{self.name}' gilt nur für die App '{self.app}'.", status=403)


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def create_token(db: DB, name: str, role: str, app: str | None = None) -> str:
    if role not in ROLES:
        raise DeployzError(f"Unbekannte Rolle '{role}'.", f"Erlaubt: {', '.join(ROLES)}")
    if db.one("SELECT 1 FROM token WHERE name=?", name):
        raise DeployzError(f"Token '{name}' existiert bereits.", "Anderen Namen wählen oder erst löschen.", 409)
    token = "dz_" + secrets.token_urlsafe(32)
    db.run("INSERT INTO token (name, hash, role, app, created) VALUES (?,?,?,?,?)",
           name, _digest(token), role, app, now())
    return token


def authenticate(db: DB, token: str) -> Actor:
    row = db.one("SELECT name, role, app FROM token WHERE hash=?", _digest(token))
    if not row:
        raise DeployzError("Ungültiges Token.", "Header 'Authorization: Bearer <token>' setzen.", 401)
    return Actor(**row)
