import json
import sqlite3
import uuid
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS setting (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS token (
  id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE, hash TEXT NOT NULL UNIQUE,
  role TEXT NOT NULL, app TEXT, created TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS health (
  app TEXT NOT NULL, env TEXT NOT NULL, healthy INTEGER NOT NULL, running INTEGER NOT NULL,
  message TEXT NOT NULL, checked TEXT NOT NULL, PRIMARY KEY (app, env));
CREATE TABLE IF NOT EXISTS app (
  name TEXT PRIMARY KEY, repo_url TEXT NOT NULL, path TEXT NOT NULL,
  dev_port INTEGER NOT NULL UNIQUE, prod_port INTEGER NOT NULL UNIQUE,
  auto_release INTEGER NOT NULL DEFAULT 1, promotion TEXT NOT NULL DEFAULT 'auto',
  daily_check INTEGER NOT NULL DEFAULT 0, created TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS secret (
  app TEXT NOT NULL, env TEXT NOT NULL, name TEXT NOT NULL, value BLOB NOT NULL,
  public INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (app, env, name));
CREATE TABLE IF NOT EXISTS release (
  id INTEGER PRIMARY KEY, app TEXT NOT NULL, ref TEXT NOT NULL, sha TEXT NOT NULL,
  status TEXT NOT NULL, error TEXT, subject TEXT, spec TEXT, dev_only TEXT, reported TEXT, created TEXT NOT NULL, UNIQUE (app, sha));
CREATE TABLE IF NOT EXISTS deployment (
  app TEXT NOT NULL, env TEXT NOT NULL, release_id INTEGER NOT NULL, compose TEXT NOT NULL,
  slot TEXT NOT NULL, state TEXT NOT NULL, updated TEXT NOT NULL, PRIMARY KEY (app, env));
CREATE TABLE IF NOT EXISTS history (
  id INTEGER PRIMARY KEY, app TEXT NOT NULL, env TEXT NOT NULL, release_id INTEGER NOT NULL,
  spec TEXT NOT NULL, at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS job (
  id INTEGER PRIMARY KEY, kind TEXT NOT NULL, app TEXT NOT NULL, release_id INTEGER, env TEXT,
  status TEXT NOT NULL, error TEXT, log TEXT NOT NULL DEFAULT '', created TEXT NOT NULL, finished TEXT);
CREATE TABLE IF NOT EXISTS finding (
  id INTEGER PRIMARY KEY, app TEXT NOT NULL, release_id INTEGER, env TEXT NOT NULL, source TEXT NOT NULL,
  fingerprint TEXT NOT NULL, title TEXT NOT NULL, severity TEXT NOT NULL, location TEXT NOT NULL,
  steps TEXT NOT NULL, evidence TEXT NOT NULL, status TEXT NOT NULL, issue_iid INTEGER, issue_url TEXT,
  count INTEGER NOT NULL, created TEXT NOT NULL, updated TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS notification (
  id INTEGER PRIMARY KEY, at TEXT NOT NULL, app TEXT NOT NULL, text TEXT NOT NULL,
  attempts INTEGER NOT NULL, sent TEXT, error TEXT);
CREATE TABLE IF NOT EXISTS event (
  id INTEGER PRIMARY KEY, at TEXT NOT NULL, actor TEXT NOT NULL, action TEXT NOT NULL,
  app TEXT, detail TEXT NOT NULL);
"""


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class DB:
    def __init__(self, path: Path):
        self.path = path
        with closing(self._connect()) as con:
            con.execute("PRAGMA journal_mode=WAL")
            con.executescript(SCHEMA)
        self._migrate()

    def _migrate(self):
        """Adds what CREATE TABLE IF NOT EXISTS does not create on existing installations."""
        if "public" not in [c["name"] for c in self.all("PRAGMA table_info(secret)")]:
            self.run("ALTER TABLE secret ADD COLUMN public INTEGER NOT NULL DEFAULT 0")
        if "dev_only" not in [c["name"] for c in self.all("PRAGMA table_info(release)")]:
            self.run("ALTER TABLE release ADD COLUMN dev_only TEXT")
            # Origin unknown: only what already ran in PROD may go there again.
            self.run("UPDATE release SET dev_only=? WHERE id NOT IN (SELECT release_id FROM history "
                     "WHERE env='prod')", "Vor dem Update angelegt: den finalen Tag erneut als Release anlegen.")
        if "reported" not in [c["name"] for c in self.all("PRAGMA table_info(release)")]:
            self.run("ALTER TABLE release ADD COLUMN reported TEXT")
            self.run("UPDATE release SET reported='skip'")  # do not report old results retroactively
        if "uid" not in [c["name"] for c in self.all("PRAGMA table_info(app)")]:
            self.run("ALTER TABLE app ADD COLUMN uid TEXT")
        for row in self.all("SELECT name FROM app WHERE uid IS NULL"):
            self.run("UPDATE app SET uid=? WHERE name=?", uuid.uuid4().hex, row["name"])
        if not self.setting("instance_id"):
            self.set_setting("instance_id", str(uuid.uuid4()))

    def _connect(self):
        con = sqlite3.connect(self.path, timeout=30)
        con.row_factory = sqlite3.Row
        return con

    def all(self, sql, *args) -> list[dict]:
        with closing(self._connect()) as con, con:
            return [dict(r) for r in con.execute(sql, args).fetchall()]

    def one(self, sql, *args) -> dict | None:
        rows = self.all(sql, *args)
        return rows[0] if rows else None

    def run(self, sql, *args) -> int:
        with closing(self._connect()) as con, con:
            return con.execute(sql, args).lastrowid

    def setting(self, key, default=None):
        row = self.one("SELECT value FROM setting WHERE key=?", key)
        return json.loads(row["value"]) if row else default

    def set_setting(self, key, value):
        self.run("INSERT INTO setting VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                 key, json.dumps(value))

    def event(self, actor, action, app=None, detail=""):
        self.run("INSERT INTO event (at, actor, action, app, detail) VALUES (?,?,?,?,?)",
                 now(), actor, action, app, detail)
