import hashlib
import json
import logging
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

logger = logging.getLogger(__name__)

DB_ENV = os.getenv("BOOKING_DB_PATH", "").strip()


def _resolve_db_path() -> Path:
    if DB_ENV:
        return Path(DB_ENV)
    data_dir = Path("/data")
    if data_dir.is_dir():
        return data_dir / "bookings.db"
    return Path("bookings.db")


DB_PATH = _resolve_db_path()
_READY = False

SCHEMA = """
CREATE TABLE IF NOT EXISTS bookings (
    booking_uid   TEXT PRIMARY KEY,
    shop_id       TEXT NOT NULL,
    user_id       TEXT NOT NULL,
    customer_name TEXT,
    phone         TEXT,
    service_name  TEXT,
    booking_date  TEXT,
    booking_time  TEXT,
    note          TEXT,
    status        TEXT NOT NULL,
    attempts      INTEGER NOT NULL DEFAULT 0,
    last_error    TEXT,
    created_at    TEXT NOT NULL,
    synced_at     TEXT
);
CREATE INDEX IF NOT EXISTS idx_bookings_shop_status ON bookings (shop_id, status);

CREATE TABLE IF NOT EXISTS kv_state (
    namespace  TEXT NOT NULL,
    key        TEXT NOT NULL,
    value      TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (namespace, key)
);
"""


@contextmanager
def _connect():
    global _READY
    if not _READY:
        _init_schema()
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH), timeout=10.0)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        yield conn
        conn.commit()
    finally:
        conn.close()


def _init_schema() -> None:
    global _READY
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH), timeout=10.0)
    try:
        conn.executescript(SCHEMA)
        conn.commit()
    finally:
        conn.close()
    _READY = True
    logger.info("booking db ready at %s", DB_PATH)


def init_db() -> None:
    _init_schema()


def make_booking_uid(shop_id: str, user_id: str, booking: dict) -> str:
    payload = "|".join(
        [
            str(shop_id).lower(),
            str(user_id),
            str(booking.get("customer_name", "")),
            str(booking.get("phone", "")),
            str(booking.get("service_name", "")),
            str(booking.get("booking_date", "")),
            str(booking.get("booking_time", "")),
        ]
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:32]


def claim_booking(shop_id: str, user_id: str, booking: dict) -> tuple:
    """Insert the booking if new. Returns (uid, state) where state is
    'new' | 'retry' | 'duplicate_synced'.
    """
    uid = make_booking_uid(shop_id, user_id, booking)
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    with _connect() as conn:
        row = conn.execute("SELECT status FROM bookings WHERE booking_uid = ?", (uid,)).fetchone()
        if row is None:
            conn.execute(
                """
                INSERT INTO bookings (
                    booking_uid, shop_id, user_id, customer_name, phone, service_name,
                    booking_date, booking_time, note, status, attempts, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending_sync', 0, ?)
                """,
                (
                    uid,
                    str(shop_id).lower(),
                    user_id,
                    booking.get("customer_name", "-"),
                    booking.get("phone", "-"),
                    booking.get("service_name", "-"),
                    booking.get("booking_date", "-"),
                    booking.get("booking_time", "-"),
                    booking.get("note", "-"),
                    now,
                ),
            )
            return uid, "new"
        if row["status"] == "synced":
            return uid, "duplicate_synced"
        return uid, "retry"


def mark_synced(uid: str) -> None:
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    with _connect() as conn:
        conn.execute(
            "UPDATE bookings SET status = 'synced', synced_at = ?, last_error = NULL WHERE booking_uid = ?",
            (now, uid),
        )


def mark_failed(uid: str, error: str) -> None:
    with _connect() as conn:
        conn.execute(
            "UPDATE bookings SET status = 'pending_sync', attempts = attempts + 1, last_error = ? WHERE booking_uid = ?",
            (str(error)[:300], uid),
        )


def list_pending(shop_id: str, limit: int = 50) -> list:
    with _connect() as conn:
        rows = conn.execute(
            "SELECT * FROM bookings WHERE shop_id = ? AND status = 'pending_sync' ORDER BY created_at LIMIT ?",
            (str(shop_id).lower(), int(limit)),
        ).fetchall()
        return [dict(row) for row in rows]


def pending_count(shop_id: str) -> int:
    with _connect() as conn:
        row = conn.execute(
            "SELECT COUNT(*) AS n FROM bookings WHERE shop_id = ? AND status = 'pending_sync'",
            (str(shop_id).lower(),),
        ).fetchone()
        return int(row["n"])


def get_booking(uid: str):
    with _connect() as conn:
        row = conn.execute("SELECT * FROM bookings WHERE booking_uid = ?", (uid,)).fetchone()
        return dict(row) if row else None


_MISSING = object()


class SqliteDict:
    """Tuple-keyed mapping backed by SQLite so state survives restarts."""

    def __init__(self, namespace: str):
        self.namespace = namespace

    @staticmethod
    def _encode(key) -> str:
        if isinstance(key, tuple):
            return "|".join(str(part) for part in key)
        return str(key)

    def get(self, key, default=None):
        with _connect() as conn:
            row = conn.execute(
                "SELECT value FROM kv_state WHERE namespace = ? AND key = ?",
                (self.namespace, self._encode(key)),
            ).fetchone()
        if row is None:
            return default
        return json.loads(row["value"])

    def __getitem__(self, key):
        value = self.get(key, _MISSING)
        if value is _MISSING:
            raise KeyError(key)
        return value

    def __setitem__(self, key, value):
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with _connect() as conn:
            conn.execute(
                "INSERT INTO kv_state (namespace, key, value, updated_at) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(namespace, key) DO UPDATE SET value = excluded.value, "
                "updated_at = excluded.updated_at",
                (self.namespace, self._encode(key), json.dumps(value, ensure_ascii=False), now),
            )

    def __contains__(self, key):
        with _connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM kv_state WHERE namespace = ? AND key = ?",
                (self.namespace, self._encode(key)),
            ).fetchone()
        return row is not None

    def pop(self, key, default=None):
        value = self.get(key, _MISSING)
        if value is _MISSING:
            return default
        with _connect() as conn:
            conn.execute(
                "DELETE FROM kv_state WHERE namespace = ? AND key = ?",
                (self.namespace, self._encode(key)),
            )
        return value

    def keys(self):
        with _connect() as conn:
            rows = conn.execute(
                "SELECT key FROM kv_state WHERE namespace = ?", (self.namespace,)
            ).fetchall()
        return [row["key"] for row in rows]

    def __iter__(self):
        return iter(self.keys())

    def __len__(self):
        with _connect() as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS n FROM kv_state WHERE namespace = ?", (self.namespace,)
            ).fetchone()
        return int(row["n"])

    def clear(self):
        with _connect() as conn:
            conn.execute("DELETE FROM kv_state WHERE namespace = ?", (self.namespace,))


def prune_state(chat_days: int = 30, pending_days: int = 7) -> int:
    """Drop stale state rows so the database file does not grow forever."""
    removed = 0
    now = datetime.now(timezone.utc)
    with _connect() as conn:
        for namespace, days in (("chat_history", chat_days), ("pending_booking", pending_days)):
            cutoff = (now - timedelta(days=days)).isoformat(timespec="seconds")
            cur = conn.execute(
                "DELETE FROM kv_state WHERE namespace = ? AND updated_at < ?",
                (namespace, cutoff),
            )
            removed += cur.rowcount or 0
        stale_keys = []
        for row in conn.execute(
            "SELECT key, value FROM kv_state WHERE namespace = 'customer_profile'"
        ).fetchall():
            try:
                payload = json.loads(row["value"])
            except Exception:
                stale_keys.append(row["key"])
                continue
            expires_at = str(payload.get("expires_at") or "")
            if not expires_at or expires_at < now.isoformat(timespec="seconds"):
                stale_keys.append(row["key"])
        for key in stale_keys:
            conn.execute(
                "DELETE FROM kv_state WHERE namespace = 'customer_profile' AND key = ?",
                (key,),
            )
            removed += 1

    return removed
