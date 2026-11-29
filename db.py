import hashlib
import logging
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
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
