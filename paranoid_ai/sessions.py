"""Persistent workspace snapshots and ownership of the existing transcript files.

All calls share the controller's operation lock. Only the short SQLite commit
changes the active session; model loading and log streaming never hold it.
"""

import json
import secrets
import sqlite3
import time
import unicodedata
from dataclasses import dataclass, replace

from .catalog import name, preset_for


def session_name(value):
    if not isinstance(value, str) or not value.isprintable():
        raise ValueError("Enter a session name without control characters.")
    title = unicodedata.normalize("NFC", value.strip())
    if not 1 <= len(title) <= 80:
        raise ValueError("Use 1 to 80 characters for the session name.")
    return title


@dataclass(frozen=True)
class Session:
    id: str
    name: str
    state: dict
    draft: str = ""
    installed: str = ""

    @classmethod
    def new(cls, title, state):
        return cls(secrets.token_hex(16), session_name(title), state)


class Sessions:
    def __init__(self, root, history):
        self.history = history
        self.path = root / "sessions.sqlite3"
        if self.path.is_symlink():
            raise ValueError("Session database cannot be a symlink")
        self.db = sqlite3.connect(self.path, check_same_thread=False, timeout=2)
        self.path.chmod(0o600)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=FULL")
        version = self.db.execute("PRAGMA user_version").fetchone()[0]
        if version not in (0, 1):
            raise ValueError("Unsupported sessions.sqlite3 version. Check the app version.")
        if not version:
            self.db.executescript("""
                BEGIN;
                CREATE TABLE sessions (
                    id TEXT PRIMARY KEY, title TEXT NOT NULL, lookup TEXT UNIQUE,
                    updated INTEGER, state TEXT, draft TEXT, installed TEXT,
                    active INTEGER UNIQUE CHECK (active = 1 OR active IS NULL)
                );
                CREATE TABLE tasks (
                    id TEXT PRIMARY KEY,
                    owner TEXT REFERENCES sessions(id) ON DELETE CASCADE
                );
                CREATE INDEX by_session ON tasks(owner);
                PRAGMA user_version=1;
            """)
            # Adopt pre-session transcripts exactly once; never rediscover
            # deleted files or trust imports as model-authored answers.
            with self.db:
                self._store(Session.new("Main", {}))
                self.db.executemany(
                    "INSERT INTO tasks VALUES (?, (SELECT id FROM sessions WHERE active=1))",
                    ((p.stem,) for p in sorted(history.glob("*.log")) if p.is_file() and not p.is_symlink()),
                )
        self.db.execute("CREATE TABLE IF NOT EXISTS pending_deletions (id TEXT PRIMARY KEY)")
        self.current = self._read(self.db.execute("SELECT * FROM sessions WHERE active=1").fetchone())
        self.cleanup()
        self.scope = secrets.token_hex(16)
        self.revision = 0

    @staticmethod
    def _read(row):
        if not row:
            raise ValueError("Session not found. Refresh the session list.")
        state = json.loads(row["state"])
        if not isinstance(state, dict):
            raise ValueError("Invalid saved session. Restore data/sessions.sqlite3 from backup.")
        return Session(row["id"], row["title"], state, row["draft"], row["installed"])

    def find(self, title):
        key = session_name(title).casefold()
        row = self.db.execute("SELECT * FROM sessions WHERE lookup=?", (key,)).fetchone()
        return self._read(row) if row else None

    def get(self, ident):
        return self._read(self.db.execute("SELECT * FROM sessions WHERE id=?", (name(ident),)).fetchone())

    def listing(self):
        return [dict(row) for row in self.db.execute("""
            SELECT id, title AS name, updated,
                   (SELECT COUNT(*) FROM tasks WHERE owner=sessions.id) AS count,
                   json_extract(state, '$.project') AS project,
                   json_extract(state, '$.options.file') AS file
            FROM sessions ORDER BY updated DESC
        """)]

    def tasks(self):
        return [row[0] for row in self.db.execute(
            "SELECT id FROM tasks WHERE owner=? ORDER BY rowid DESC", (self.current.id,)
        )]

    def owns(self, ident, session=None):
        return bool(self.db.execute(
            "SELECT 1 FROM tasks WHERE id=? AND owner=?",
            (name(ident), (session or self.current).id),
        ).fetchone())

    def _store(self, session):
        state = session.state
        if "permissions" in state:
            # An endpoint opt-in or an exception to model isolation is
            # temporary consent, not a durable preference.
            permissions = {**state["permissions"], "external": False}
            if preset_for(state.get("options", {}).get("file")).get("isolated"):
                permissions.update(access=False, internet=False)
            state = {**state, "permissions": permissions}
        self.db.execute("""
            INSERT INTO sessions VALUES (?,?,?,?,?,?,?,1)
            ON CONFLICT(id) DO UPDATE SET
                title=excluded.title, lookup=excluded.lookup, updated=excluded.updated,
                state=excluded.state, draft=excluded.draft, installed=excluded.installed, active=1
        """, (
            session.id, session.name, session.name.casefold(), time.time_ns() // 1_000_000,
            json.dumps(state, ensure_ascii=False, allow_nan=False),
            session.draft, session.installed,
        ))

    def save(self, session, task=None):
        switching = self.current.id != session.id
        with self.db:
            if switching:
                self.db.execute("UPDATE sessions SET active=NULL WHERE active=1")
            self._store(session)
            if task:
                self.db.execute("INSERT INTO tasks VALUES (?,?)", (name(task), session.id))
        if switching:
            self.scope = secrets.token_hex(16)
        self.current = session

    def rename(self, ident, title):
        self.get(ident)
        title = session_name(title)
        other = self.find(title)
        if other and other.id != ident:
            raise ValueError("That session name is already in use.")
        with self.db:
            self.db.execute("UPDATE sessions SET title=?, lookup=? WHERE id=?",
                            (title, title.casefold(), ident))
        if ident == self.current.id:
            self.current = replace(self.current, name=title)
        self.revision += 1

    def delete(self, ident, confirmation):
        if ident == self.current.id:
            raise ValueError("Open a different session before deleting this one.")
        target = self.get(ident)
        if confirmation != target.name:
            raise ValueError("Confirm the current session name before deleting it.")
        # Commit the deletion first. Never remove a live transcript if the
        # database is full or read-only. Retry interrupted cleanup at startup.
        with self.db:
            self.db.execute("INSERT INTO pending_deletions SELECT id FROM tasks WHERE owner=?", (ident,))
            self.db.execute("DELETE FROM sessions WHERE id=?", (ident,))
        self.revision += 1
        return self.cleanup()

    def cleanup(self):
        removed = []
        failed = False
        for row in self.db.execute("SELECT id FROM pending_deletions"):
            try:
                for ext in (".log", ".result.json", ".stats.json"):
                    (self.history / (name(row[0]) + ext)).unlink(missing_ok=True)
                removed.append((row[0],))
            except (OSError, ValueError):
                failed = True
        if removed:
            with self.db:
                self.db.executemany("DELETE FROM pending_deletions WHERE id=?", removed)
        return not failed
