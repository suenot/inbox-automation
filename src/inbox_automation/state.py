"""Private local state: account bindings and the journal that keeps a message from being sent twice."""

from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3

from .errors import InboxError

TRANSITIONS = {"preparing": {"failed", "submitting"}, "submitting": {"failed", "uncertain", "sent"}, "uncertain": {"uncertain"}}
INTERRUPTED = {"code": "INTERRUPTED_SUBMISSION", "message": "Interrupted at the last step; look whether it arrived before another request."}
POSTS = "@posts"   # stands in the journal where a message has its conversation


def private_dir(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.chmod(0o700)
    return path


def account_name(value: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", value):
        raise InboxError("INVALID_ACCOUNT", "Account must contain 1-64 ASCII letters, digits, _ or -.")
    return value


def request_id(value: str) -> str:
    if not value.strip() or len(value) > 200:
        raise InboxError("INVALID_REQUEST_ID", "Request ID must have 1-200 characters.")
    return value


def canonical(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


class State:
    def __init__(self, root: Path):
        self.root = private_dir(root)
        self.db_path = root / "journal.sqlite3"
        with self.connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS accounts (
                    account TEXT PRIMARY KEY, member_id TEXT NOT NULL UNIQUE, handle TEXT NOT NULL, name TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS requests (
                    account TEXT NOT NULL, request_id TEXT NOT NULL, conversation TEXT NOT NULL,
                    fingerprint TEXT NOT NULL, status TEXT NOT NULL, result TEXT, error TEXT,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY (account, request_id)
                );
            """)
        self.db_path.chmod(0o600)

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.db_path, timeout=5)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA synchronous=FULL")
        try:
            with db:
                yield db
        finally:
            db.close()

    @contextmanager
    def lock(self, account: str):
        """One process per browser profile; a second one would corrupt it."""
        fd = os.open(self.directory(account) / "profile.lock", os.O_CREAT | os.O_RDWR, 0o600)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise InboxError("PROFILE_BUSY", "Another process is using this account, for example a running serve.", 3) from None
            yield
        finally:
            os.close(fd)

    def directory(self, account: str) -> Path:
        return private_dir(private_dir(self.root / "accounts") / account_name(account))

    def profile(self, account: str) -> Path:
        return private_dir(self.directory(account) / "profile")

    def account(self, account: str) -> dict:
        with self.connect() as db:
            row = db.execute("SELECT * FROM accounts WHERE account=?", (account_name(account),)).fetchone()
        if row is None:
            raise InboxError("UNKNOWN_ACCOUNT", "This account is not signed in; run login first.")
        return dict(row)

    def accounts(self) -> list[dict]:
        with self.connect() as db:
            return [dict(r) for r in db.execute("SELECT * FROM accounts ORDER BY account")]

    def bind(self, account: str, member_id: str, handle: str, name: str):
        with self.connect() as db:
            rows = db.execute("SELECT * FROM accounts WHERE account=? OR member_id=?", (account, member_id)).fetchall()
            if any(r["account"] != account or r["member_id"] != member_id for r in rows):
                raise InboxError("ACCOUNT_BINDING_CONFLICT", "This alias or this profile is already bound differently.")
            db.execute("INSERT INTO accounts VALUES (?,?,?,?) ON CONFLICT(account) DO UPDATE SET handle=excluded.handle, name=excluded.name",
                       (account, member_id, handle, name))

    def forget(self, account: str):
        """Drop the binding and the browser profile. The journal stays, so an old request cannot be sent again."""
        shutil.rmtree(self.root / "accounts" / account_name(account), ignore_errors=True)
        with self.connect() as db:
            db.execute("DELETE FROM accounts WHERE account=?", (account,))

    def get(self, account: str, request: str) -> dict | None:
        with self.connect() as db:
            row = db.execute("SELECT * FROM requests WHERE account=? AND request_id=?", (account, request)).fetchone()
        return dict(row) if row else None

    def posts(self, account: str, limit: int) -> list[dict]:
        """Latest first."""
        with self.connect() as db:
            return [dict(r) for r in db.execute("SELECT * FROM requests WHERE account=? AND conversation=? ORDER BY updated_at DESC, rowid DESC LIMIT ?",
                                                (account, POSTS, limit))]

    def sent_count(self, account: str, hours: int = 24, posts=False) -> int:
        with self.connect() as db:
            return db.execute("""SELECT COUNT(*) FROM requests WHERE account=? AND status IN ('submitting','sent','uncertain')
                AND updated_at >= datetime('now', ?) AND (conversation=?) = ?""", (account, f"-{int(hours)} hours", POSTS, posts)).fetchone()[0]

    def start(self, account: str, request: str, conversation: str, fingerprint: str, result=None):
        with self.connect() as db:
            db.execute("""INSERT INTO requests (account, request_id, conversation, fingerprint, status, result) VALUES (?,?,?,?,'preparing',?)
                ON CONFLICT(account, request_id) DO UPDATE SET status='preparing', error=NULL, updated_at=CURRENT_TIMESTAMP
                WHERE status IN ('preparing','failed')""", (account, request, conversation, fingerprint, canonical(result) if result is not None else None))

    def finish(self, account: str, request: str, status: str, error=None, result=None):
        with self.connect() as db:
            row = db.execute("SELECT status FROM requests WHERE account=? AND request_id=?", (account, request)).fetchone()
            if not row or status not in TRANSITIONS.get(row["status"], set()):
                raise InboxError("INVALID_TRANSITION", "Invalid journal status transition.", 3)
            db.execute("UPDATE requests SET status=?, error=?, result=COALESCE(?, result), updated_at=CURRENT_TIMESTAMP WHERE account=? AND request_id=?",
                       (status, canonical(error) if error else None, canonical(result) if result is not None else None, account, request))

    def recover(self, row: dict) -> dict:
        """A row left at the send boundary by a dead process may or may not have been sent."""
        if row["status"] != "submitting":
            return row
        self.finish(row["account"], row["request_id"], "uncertain", INTERRUPTED)
        return self.get(row["account"], row["request_id"])
