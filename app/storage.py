"""Persistent per-user data in one SQLite file (DATA_DIR/app.db).

Users and free minutes, conversation history (for the user and for the agent's
memory), imported contacts, encrypted Gmail tokens and browser-shortcut tokens.
SQLite keeps the stack to one container. A single connection guarded by a lock
is plenty for this traffic, and it's safe across the web and agent threads.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
  email TEXT PRIMARY KEY, name TEXT, provider TEXT, created REAL, last_seen REAL,
  bonus_seconds INTEGER NOT NULL DEFAULT 0, unlimited INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS conversations (
  id TEXT PRIMARY KEY, user TEXT NOT NULL, kind TEXT, started REAL, last_active REAL, ended REAL,
  reason TEXT, seconds INTEGER NOT NULL DEFAULT 0, summary TEXT);
CREATE INDEX IF NOT EXISTS conv_user ON conversations(user, started);
CREATE TABLE IF NOT EXISTS messages (
  id INTEGER PRIMARY KEY AUTOINCREMENT, conv TEXT NOT NULL, ts REAL, role TEXT, text TEXT);
CREATE INDEX IF NOT EXISTS msg_conv ON messages(conv, id);
CREATE TABLE IF NOT EXISTS user_contacts (
  user TEXT NOT NULL, id TEXT NOT NULL, data TEXT NOT NULL, created REAL, PRIMARY KEY (user, id));
CREATE TABLE IF NOT EXISTS mail_accounts (
  user TEXT PRIMARY KEY, provider TEXT, address TEXT, token_enc TEXT, updated REAL);
CREATE TABLE IF NOT EXISTS widget_tokens (
  hash TEXT PRIMARY KEY, user TEXT NOT NULL, created REAL, revoked INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS mail_sends (user TEXT, ts REAL);
"""

MAX_MESSAGE_CHARS = 2000
MAX_USER_CONTACTS = 5000


class Store:
    def __init__(self, path: str | Path, *, free_seconds: int, admins: tuple[str, ...] = (), secret: str = ""):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        self.free_seconds = free_seconds
        self.admins = {a.lower() for a in admins}
        self._aes = AESGCM(hashlib.sha256(("mail-tokens:" + secret).encode()).digest()) if secret else None
        with self._lock:
            self._db.execute("PRAGMA journal_mode=WAL")
            self._db.executescript(SCHEMA)
            # Conversations still "open" from a crash or restart are closed at their last activity.
            self._db.execute("UPDATE conversations SET ended = last_active, reason = 'interrupted' WHERE ended IS NULL")

    def _q(self, sql: str, args: tuple = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self._db.execute(sql, args).fetchall()

    def _x(self, sql: str, args: tuple = ()) -> None:
        with self._lock:
            self._db.execute(sql, args)

    # ----------------------------------------------------------------- users
    def upsert_user(self, email: str, name: str = "", provider: str = "") -> None:
        now = time.time()
        self._x("""INSERT INTO users(email, name, provider, created, last_seen) VALUES (?,?,?,?,?)
                   ON CONFLICT(email) DO UPDATE SET last_seen=excluded.last_seen,
                   name=COALESCE(NULLIF(excluded.name,''), users.name), provider=excluded.provider""",
                (email.lower(), name, provider, now, now))

    def grant_minutes(self, email: str, minutes: float) -> None:
        self.upsert_user(email)
        self._x("UPDATE users SET bonus_seconds = bonus_seconds + ? WHERE email = ?", (int(minutes * 60), email.lower()))

    def set_unlimited(self, email: str, unlimited: bool = True) -> None:
        self.upsert_user(email)
        self._x("UPDATE users SET unlimited = ? WHERE email = ?", (int(unlimited), email.lower()))

    def quota(self, email: str) -> dict[str, Any]:
        email = email.lower()
        row = self._q("SELECT bonus_seconds, unlimited FROM users WHERE email = ?", (email,))
        bonus, unlimited = (row[0]["bonus_seconds"], bool(row[0]["unlimited"])) if row else (0, False)
        unlimited = unlimited or email in self.admins or email == "dev@localhost"
        used = self._q("SELECT COALESCE(SUM(seconds), 0) AS s FROM conversations WHERE user = ?", (email,))[0]["s"]
        limit = self.free_seconds + bonus
        return {"unlimited": unlimited, "limit_s": limit, "used_s": int(used),
                "remaining_s": 10**9 if unlimited else max(0, limit - int(used))}

    def usage_report(self) -> list[dict[str, Any]]:
        rows = self._q("""SELECT u.email, u.bonus_seconds, u.unlimited, COALESCE(SUM(c.seconds),0) AS used,
                          COUNT(c.id) AS convs FROM users u LEFT JOIN conversations c ON c.user = u.email
                          GROUP BY u.email ORDER BY used DESC""")
        return [dict(r) for r in rows]

    # --------------------------------------------------------- conversations
    def start_conversation(self, conv_id: str, user: str, kind: str) -> None:
        now = time.time()
        self._x("INSERT OR REPLACE INTO conversations(id, user, kind, started, last_active, seconds) VALUES (?,?,?,?,?,0)",
                (conv_id, user.lower(), kind, now, now))

    def touch(self, conv_id: str) -> None:
        """Heartbeat while a conversation is live: billed seconds stay current even if we crash."""
        now = time.time()
        self._x("UPDATE conversations SET last_active = ?, seconds = CAST(? - started AS INTEGER) "
                "WHERE id = ? AND ended IS NULL", (now, now, conv_id))

    def end_conversation(self, conv_id: str, reason: str, summary: str = "") -> None:
        self.touch(conv_id)
        self._x("UPDATE conversations SET ended = last_active, reason = ?, summary = ? WHERE id = ? AND ended IS NULL",
                (reason, summary[:500], conv_id))

    def add_message(self, conv_id: str, role: str, text: str) -> None:
        text = (text or "").strip()
        if text:
            self._x("INSERT INTO messages(conv, ts, role, text) VALUES (?,?,?,?)",
                    (conv_id, time.time(), role, text[:MAX_MESSAGE_CHARS]))

    def history(self, user: str, limit: int = 20) -> list[dict[str, Any]]:
        convs = self._q("SELECT * FROM conversations WHERE user = ? ORDER BY started DESC LIMIT ?", (user.lower(), limit))
        out = []
        for c in convs:
            msgs = self._q("SELECT ts, role, text FROM messages WHERE conv = ? ORDER BY id", (c["id"],))
            out.append({**dict(c), "messages": [dict(m) for m in msgs]})
        return out

    def delete_history(self, user: str) -> None:
        """Deletes transcripts and summaries. Usage seconds are kept (they're billing, not content)."""
        with self._lock:
            ids = [r["id"] for r in self._db.execute("SELECT id FROM conversations WHERE user = ?", (user.lower(),))]
            self._db.executemany("DELETE FROM messages WHERE conv = ?", [(i,) for i in ids])
            self._db.execute("UPDATE conversations SET summary = NULL WHERE user = ?", (user.lower(),))

    def memory_for_agent(self, user: str, conversations: int = 3, per_conv: int = 4) -> str:
        """A short, factual recap of the user's recent sessions for the agent's context."""
        lines = []
        for c in self.history(user, limit=conversations):
            said = [m["text"][:140] for m in c["messages"] if m["role"] == "user"][:per_conv]
            if not said and not c.get("summary"):
                continue
            when = time.strftime("%Y-%m-%d", time.gmtime(c["started"]))
            parts = [f"- {when}:"]
            if said:
                parts.append("they said " + "; ".join(f'"{s}"' for s in said))
            if c.get("summary"):
                parts.append(f"(outcome: {c['summary']})")
            lines.append(" ".join(parts))
        return "\n".join(lines)

    # ----------------------------------------------------- imported contacts
    def list_contacts(self, user: str) -> list[dict[str, Any]]:
        rows = self._q("SELECT data FROM user_contacts WHERE user = ? ORDER BY created DESC", (user.lower(),))
        return [json.loads(r["data"]) for r in rows]

    def add_contacts(self, user: str, contacts: list[dict[str, Any]]) -> int:
        existing = len(self._q("SELECT 1 FROM user_contacts WHERE user = ?", (user.lower(),)))
        room = max(0, MAX_USER_CONTACTS - existing)
        now = time.time()
        with self._lock:
            self._db.executemany("INSERT OR IGNORE INTO user_contacts(user, id, data, created) VALUES (?,?,?,?)",
                                 [(user.lower(), c["id"], json.dumps(c), now) for c in contacts[:room]])
        return min(len(contacts), room)

    def clear_contacts(self, user: str) -> None:
        self._x("DELETE FROM user_contacts WHERE user = ?", (user.lower(),))

    # ------------------------------------------------------------ mail tokens
    def save_mail(self, user: str, provider: str, address: str, token: dict[str, Any]) -> None:
        if not self._aes:
            raise RuntimeError("SESSION_SECRET is required to store mail tokens")
        nonce = os.urandom(12)
        blob = base64.b64encode(nonce + self._aes.encrypt(nonce, json.dumps(token).encode(), user.encode())).decode()
        self._x("INSERT OR REPLACE INTO mail_accounts(user, provider, address, token_enc, updated) VALUES (?,?,?,?,?)",
                (user.lower(), provider, address, blob, time.time()))

    def get_mail(self, user: str) -> dict[str, Any] | None:
        rows = self._q("SELECT * FROM mail_accounts WHERE user = ?", (user.lower(),))
        if not rows or not self._aes:
            return None
        raw = base64.b64decode(rows[0]["token_enc"])
        try:
            token = json.loads(self._aes.decrypt(raw[:12], raw[12:], user.lower().encode()))
        except Exception:
            return None  # key changed (new SESSION_SECRET): treat as disconnected
        return {"provider": rows[0]["provider"], "address": rows[0]["address"], "token": token}

    def delete_mail(self, user: str) -> None:
        self._x("DELETE FROM mail_accounts WHERE user = ?", (user.lower(),))

    def mail_sends_today(self, user: str) -> int:
        return self._q("SELECT COUNT(*) AS n FROM mail_sends WHERE user = ? AND ts > ?",
                       (user.lower(), time.time() - 86400))[0]["n"]

    def record_mail_send(self, user: str) -> None:
        self._x("INSERT INTO mail_sends(user, ts) VALUES (?,?)", (user.lower(), time.time()))

    # --------------------------------------------------------- shortcut tokens
    def create_widget_token(self, user: str) -> str:
        """One active shortcut per user; creating a new one revokes the old."""
        raw = "mva_" + secrets.token_urlsafe(32)
        with self._lock:
            self._db.execute("UPDATE widget_tokens SET revoked = 1 WHERE user = ?", (user.lower(),))
            self._db.execute("INSERT INTO widget_tokens(hash, user, created) VALUES (?,?,?)",
                             (_sha(raw), user.lower(), time.time()))
        return raw

    def widget_user(self, raw: str) -> str | None:
        rows = self._q("SELECT user FROM widget_tokens WHERE hash = ? AND revoked = 0", (_sha(raw or ""),))
        return rows[0]["user"] if rows else None

    def revoke_widget_tokens(self, user: str) -> None:
        self._x("UPDATE widget_tokens SET revoked = 1 WHERE user = ?", (user.lower(),))

    def has_widget_token(self, user: str) -> bool:
        return bool(self._q("SELECT 1 FROM widget_tokens WHERE user = ? AND revoked = 0", (user.lower(),)))


def _sha(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()


_store: Store | None = None
_store_lock = threading.Lock()


def store() -> Store:
    global _store
    with _store_lock:
        if _store is None:
            from app.config import get_settings

            s = get_settings()
            _store = Store(Path(s.data_dir) / "app.db", free_seconds=s.free_minutes * 60, admins=s.admin_emails,
                           secret=s.session_secret.get_secret_value())
        return _store


def set_store(new: Store | None) -> None:
    """Tests: install a temporary store."""
    global _store
    with _store_lock:
        _store = new
