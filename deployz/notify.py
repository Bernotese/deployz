"""Telegram notifications about PROD. They are stored in the database first and sent separately,
so that a slow or broken Telegram holds up neither deploys nor monitoring."""
import http.client
import json
import re
import urllib.error
import urllib.request

from . import config
from .auth import Actor
from .db import now
from .deploy import PROD
from .errors import DeployzError

API = "https://api.telegram.org"
TOKEN = re.compile(r"^\d+:[A-Za-z0-9_-]{20,}$")
CHAT = re.compile(r"^(-?\d+|@[A-Za-z0-9_]{5,})$")
MAX_ATTEMPTS = 20


class Telegram:
    def __init__(self, token: str, api: str = API):
        self.token, self.api = token, api

    def call(self, method: str, **body):
        request = urllib.request.Request(f"{self.api}/bot{self.token}/{method}", data=json.dumps(body).encode(),
                                         headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                return json.load(response)["result"]
        # Never build error texts from the URL: it contains the bot token.
        except urllib.error.HTTPError as error:
            hint = {401: "Bot-Token prüfen.", 400: "Chat-ID prüfen.", 403: "Dem Bot zuerst schreiben bzw. ihn in "
                    "die Gruppe holen.", 409: "Für diesen Bot ist ein Webhook aktiv."}.get(error.code, "")
            raise DeployzError(f"Telegram antwortet mit {error.code}.", hint, 502) from None
        except (OSError, http.client.HTTPException, ValueError, KeyError) as error:
            raise DeployzError(f"Telegram nicht erreichbar ({type(error).__name__}).", status=502) from None


class Notifications:
    """Mixin for Service."""

    telegram_api = API

    def telegram(self) -> Telegram | None:
        token = self.sealed_setting("telegram_token")
        return Telegram(token, self.telegram_api) if token else None

    def configure_telegram(self, actor: Actor, token: str | None = None, chat_id: str | None = None):
        """None or empty = unchanged."""
        actor.require("admin")
        token, chat_id = (token or "").strip(), (chat_id or "").strip()
        if token and not TOKEN.match(token):
            raise DeployzError("Das ist kein Bot-Token.", "Format von @BotFather: 123456789:AA…")
        if chat_id and not CHAT.match(chat_id):
            raise DeployzError("Ungültige Chat-ID.", "Zahl (Gruppen negativ) oder @kanalname.")
        if token:
            self.db.set_setting("telegram_token", self.vault.seal(token).decode())
        if chat_id:
            self.db.set_setting("telegram_chat", chat_id)
        self.db.event(actor.name, "configure_telegram")

    def disable_telegram(self, actor: Actor):
        actor.require("admin")
        self.db.run("DELETE FROM setting WHERE key IN ('telegram_token','telegram_chat')")
        self.db.run("DELETE FROM notification WHERE sent IS NULL")
        self.db.event(actor.name, "disable_telegram")

    def telegram_status(self) -> dict:
        failed = self.db.one("SELECT error FROM notification WHERE sent IS NULL AND error IS NOT NULL "
                             "ORDER BY id DESC")
        return {"token": bool(self.db.setting("telegram_token")), "chat_id": self.db.setting("telegram_chat"),
                "pending": self.db.one("SELECT COUNT(*) AS n FROM notification WHERE sent IS NULL "
                                       "AND attempts < ?", MAX_ATTEMPTS)["n"],
                "last_error": failed["error"] if failed else None}

    def telegram_chats(self, actor: Actor) -> list[dict]:
        """Chats that recently wrote to the bot, to find the chat ID."""
        actor.require("admin")
        client = self.telegram()
        if not client:
            raise DeployzError("Zuerst das Bot-Token speichern.")
        chats = {}
        for update in client.call("getUpdates"):
            message = update.get("message") or update.get("channel_post") or update.get("my_chat_member") or {}
            chat = message.get("chat")
            if chat:
                name = chat.get("title") or chat.get("username") or chat.get("first_name") or ""
                chats[chat["id"]] = {"id": str(chat["id"]), "name": name, "type": chat.get("type", "")}
        return list(chats.values())

    def test_telegram(self, actor: Actor):
        actor.require("promote")
        client, chat = self.telegram(), self.db.setting("telegram_chat")
        if not (client and chat):
            raise DeployzError("Telegram ist noch nicht vollständig eingerichtet.", "Bot-Token und Chat-ID speichern.")
        client.call("sendMessage", chat_id=chat, text="deployz: Testnachricht. Meldungen zu PROD kommen hier an.")

    def notify(self, app: str, text: str):
        """Queue a PROD notification. Does nothing unless Telegram is set up."""
        if not (self.db.setting("telegram_token") and self.db.setting("telegram_chat")):
            return
        record = self.db.one("SELECT * FROM app WHERE name=?", app)
        if record:
            url = self.url(record, PROD)
            if "<server>" not in url:
                text = f"{text}\n{url}"
        domain = self.db.setting("base_domain")
        if domain:
            scheme = "http" if self.db.setting("tls", "off") == "off" else "https"
            text = f"{text}\nDetails: {scheme}://{config.DASHBOARD_HOST}.{domain}/ui/apps/{app}"
        self.db.run("INSERT INTO notification (at, app, text, attempts) VALUES (?,?,?,0)",
                    now(), app, self.mask(app, text)[:4000])
        self.notify_wakeup.set()

    def send_notifications(self):
        """Sends in order; on the first error it retries later."""
        client, chat = self.telegram(), self.db.setting("telegram_chat")
        if not (client and chat):
            return
        for row in self.db.all("SELECT * FROM notification WHERE sent IS NULL AND attempts < ? ORDER BY id LIMIT 20",
                               MAX_ATTEMPTS):
            try:
                # No parse_mode: titles from logs and tests are never read as formatting.
                client.call("sendMessage", chat_id=chat, text=row["text"], disable_web_page_preview=True)
            except DeployzError as error:
                self.db.run("UPDATE notification SET attempts=attempts+1, error=? WHERE id=?",
                            f"{error.message} {error.hint}".strip(), row["id"])
                return
            self.db.run("UPDATE notification SET sent=?, error=NULL WHERE id=?", now(), row["id"])

    # ---- Events

    def notify_job(self, job: dict, status: str, error: str | None):
        """Result of a promotion or rollback in PROD."""
        if job["env"] != PROD or job["kind"] not in ("promote", "rollback"):
            return
        app = job["app"]
        ref = self.db.one("SELECT ref, subject FROM release WHERE id=?", job["release_id"])
        if status == "failed":
            current = self.deployment(app, PROD)
            running = ("Es läuft noch keine Version in PROD." if not current else
                       "Die vorherige Version läuft weiter." if current["state"] == "running" else
                       "Achtung: PROD läuft gerade nicht.")
            what = "Update" if job["kind"] == "promote" else "Rollback"
            self.notify(app, f"❌ {app}: {what} auf {ref['ref']} fehlgeschlagen.\n{running}\n{(error or '')[:600]}")
        elif job["kind"] == "rollback":
            self.notify(app, f"↩️ {app}: PROD wurde auf {ref['ref']} zurückgerollt.")
        else:
            history = self.db.all("SELECT r.ref FROM history h JOIN release r ON r.id=h.release_id "
                                  "WHERE h.app=? AND h.env=? ORDER BY h.id DESC LIMIT 2", app, PROD)
            head = (f"🔄 {app}: PROD aktualisiert, {history[1]['ref']} → {ref['ref']}." if len(history) > 1
                    else f"🚀 {app}: neu in PROD deployt, Version {ref['ref']}.")
            changes = (ref["subject"] or "")[:600]
            self.notify(app, f"{head}\n{changes}".strip())
