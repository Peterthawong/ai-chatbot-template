import hashlib
import json
import logging
import os
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

logger = logging.getLogger(__name__)

DB_ENV = os.getenv("BOOKING_DB_PATH", "").strip()
_THAI_TZ = timezone(timedelta(hours=7))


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

CREATE TABLE IF NOT EXISTS services (
    shop_id      TEXT NOT NULL,
    service_name TEXT NOT NULL,
    duration_min INTEGER NOT NULL CHECK (duration_min > 0),
    PRIMARY KEY (shop_id, service_name)
);

CREATE TABLE IF NOT EXISTS kv_state (
    namespace  TEXT NOT NULL,
    key        TEXT NOT NULL,
    value      TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (namespace, key)
);

CREATE TABLE IF NOT EXISTS appointment_commits (
    commit_id        TEXT PRIMARY KEY NOT NULL,
    parent_commit_id TEXT REFERENCES appointment_commits(commit_id)
                     ON DELETE RESTRICT ON UPDATE RESTRICT,
    stream_id        TEXT NOT NULL,
    timestamp        TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    actor_type       TEXT NOT NULL
                     CHECK (actor_type IN ('ai','admin','system','patient')),
    actor_id         TEXT NOT NULL,
    action           TEXT NOT NULL
                     CHECK (action IN (
                         'CREATE','RESCHEDULE','CANCEL','NO_SHOW','COMPLETE',
                         'HOLD','RELEASE_HOLD','AMEND_NOTE','SHADOW_VALIDATION'
                     )),
    prev_state       TEXT,
    new_state        TEXT NOT NULL,
    intent_payload   TEXT,
    validation_hash  TEXT NOT NULL,
    rules_version    TEXT NOT NULL,
    idempotency_key  TEXT UNIQUE NOT NULL,
    rag_source_ids   TEXT NOT NULL DEFAULT '[]',
    CONSTRAINT chk_stream_not_empty CHECK (length(stream_id) > 0),
    CONSTRAINT chk_actor_not_empty  CHECK (length(actor_id) > 0),
    CONSTRAINT chk_hash_not_empty   CHECK (length(validation_hash) > 0),
    CONSTRAINT chk_rules_not_empty  CHECK (length(rules_version) > 0)
);

CREATE TRIGGER IF NOT EXISTS appointment_commits_no_update
BEFORE UPDATE ON appointment_commits
BEGIN
    SELECT RAISE(ABORT, 'appointment_commits is append-only: UPDATE not allowed');
END;

CREATE TRIGGER IF NOT EXISTS appointment_commits_no_delete
BEFORE DELETE ON appointment_commits
BEGIN
    SELECT RAISE(ABORT, 'appointment_commits is append-only: DELETE not allowed');
END;

CREATE INDEX IF NOT EXISTS idx_commits_stream_ts
    ON appointment_commits(stream_id, timestamp DESC);
CREATE INDEX IF NOT EXISTS idx_commits_parent
    ON appointment_commits(parent_commit_id);
CREATE INDEX IF NOT EXISTS idx_commits_actor
    ON appointment_commits(actor_type, actor_id, timestamp DESC);
CREATE INDEX IF NOT EXISTS idx_commits_action_ts
    ON appointment_commits(action, timestamp DESC);

CREATE VIEW IF NOT EXISTS v_appointment_current_state AS
SELECT
    c.stream_id        AS appointment_id,
    c.commit_id        AS latest_commit_id,
    c.timestamp        AS last_updated,
    c.new_state        AS state_json,
    c.action           AS last_action,
    c.actor_type       AS last_actor_type,
    c.actor_id         AS last_actor_id
FROM appointment_commits c
INNER JOIN (
    SELECT stream_id, MAX(rowid) AS max_rowid
    FROM appointment_commits
    GROUP BY stream_id
) latest
    ON c.rowid = latest.max_rowid;
"""


@contextmanager
def _connect(write_lock: bool = False):
    global _READY
    if not _READY:
        _init_schema()
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH), timeout=10.0)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys = ON")
        if write_lock:
            conn.execute("BEGIN IMMEDIATE")
        yield conn
        conn.commit()
    finally:
        conn.close()


def _init_schema() -> None:
    global _READY
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH), timeout=10.0)
    try:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA journal_mode=WAL")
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


def _slot_bookable(booking_date: str, booking_time: str) -> bool:
    """A slot check only makes sense for a normalised ISO date and HH:MM time."""
    d = (booking_date or "").strip()
    t = (booking_time or "").strip()
    if len(d) != 10 or d[4] != "-" or d[7] != "-":
        return False
    if len(t) != 5 or t[2] != ":":
        return False
    return d.replace("-", "").isdigit() and t.replace(":", "").isdigit()


def _hhmm_to_minutes(value) -> int | None:
    """Return minutes since midnight for an HH:MM string, or None if unusable."""
    text = str(value or "").strip()
    if len(text) != 5 or text[2] != ":":
        return None
    hours, minutes = text[:2], text[3:]
    if not (hours.isdigit() and minutes.isdigit()):
        return None
    if int(hours) > 23 or int(minutes) > 59:
        return None
    return int(hours) * 60 + int(minutes)


def _service_minutes(conn, shop_id: str, service_name: str) -> int:
    """Duration for a service: services.duration_min, else DEFAULT_SERVICE_MINUTES.

    The env fallback is read on every call, not at import, so it can be changed
    at runtime (tests rely on that).
    """
    raw = os.getenv("DEFAULT_SERVICE_MINUTES", "").strip()
    try:
        default = int(raw)
    except ValueError:
        default = 60
    if default <= 0:
        default = 60
    name = str(service_name or "").strip()
    if not name:
        return default
    row = conn.execute(
        "SELECT duration_min FROM services WHERE shop_id = ? AND service_name = ?",
        (str(shop_id).lower(), name),
    ).fetchone()
    if row is None:
        return default
    return int(row[0])


def _shop_capacity() -> int:
    """How many bookings one shop can run at the same time.

    Read on every call, not at import, so a shop can be retuned without a
    redeploy. Anything unparseable or below one falls back to one room, which
    is the behaviour before capacity existed.
    """
    raw = (os.getenv("SHOP_CAPACITY", "1") or "1").strip()
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return 1
    return value if value > 0 else 1


def _slot_taken(
    conn,
    shop_id: str,
    booking_date: str,
    booking_time: str,
    service_name: str | None = None,
) -> bool:
    """True when the shop has no room left for [start, start + duration).

    Every live booking that day whose interval overlaps is counted, and the
    slot is taken once that count reaches SHOP_CAPACITY. Touching edges do not
    overlap: 10:00 plus 60 minutes ends at 11:00, so 11:00 is free.
    """
    start = _hhmm_to_minutes(booking_time)
    if start is None:
        return False
    end = start + _service_minutes(conn, shop_id, service_name)
    capacity = _shop_capacity()
    overlaps = 0
    rows = conn.execute(
        "SELECT booking_time, service_name FROM bookings"
        " WHERE shop_id = ? AND booking_date = ? AND status != 'cancelled'",
        (str(shop_id).lower(), booking_date),
    ).fetchall()
    for other_time, other_service in rows:
        other_start = _hhmm_to_minutes(other_time)
        if other_start is None:
            continue
        other_end = other_start + _service_minutes(conn, shop_id, other_service)
        if start < other_end and other_start < end:
            overlaps += 1
            if overlaps >= capacity:
                return True
    return False


def claim_booking(shop_id: str, user_id: str, booking: dict) -> tuple:
    """Insert the booking if new. Returns (uid, state) where state is
    'new' | 'retry' | 'duplicate_synced'.
    """
    uid = make_booking_uid(shop_id, user_id, booking)
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    with _connect(write_lock=True) as conn:
        row = conn.execute("SELECT status FROM bookings WHERE booking_uid = ?", (uid,)).fetchone()
        if row is None:
            _slot_date = str(booking.get("booking_date", "")).strip()
            _slot_time = str(booking.get("booking_time", "")).strip()
            _slot_service = str(booking.get("service_name", "")).strip()
            if _slot_bookable(_slot_date, _slot_time) and _slot_taken(
                conn, shop_id, _slot_date, _slot_time, _slot_service
            ):
                logger.info("[%s] slot already booked %s %s", shop_id, _slot_date, _slot_time)
                return uid, "slot_taken"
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
        if row["status"] == "cancelled":
            _slot_date = str(booking.get("booking_date", "")).strip()
            _slot_time = str(booking.get("booking_time", "")).strip()
            _slot_service = str(booking.get("service_name", "")).strip()
            if _slot_bookable(_slot_date, _slot_time) and _slot_taken(
                conn, shop_id, _slot_date, _slot_time, _slot_service
            ):
                logger.info("[%s] slot already booked %s %s", shop_id, _slot_date, _slot_time)
                return uid, "slot_taken"
            conn.execute(
                "UPDATE bookings SET status = 'pending_sync', attempts = 0,"
                " last_error = NULL, synced_at = NULL, created_at = ?"
                " WHERE booking_uid = ?",
                (now, uid),
            )
            logger.info("[%s] cancelled booking re-opened uid=%s", shop_id, uid[:8])
            return uid, "new"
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


def list_bookings(shop_id: str, include_cancelled: bool = False, limit: int = 200) -> list:
    """Return a shop's bookings, newest first, for the admin views.

    limit is clamped to 1..1000 and anything unparseable falls back to the
    default, so a bad query string cannot dump the whole table. Cancelled rows
    are hidden unless include_cancelled is true.
    """
    try:
        max_rows = int(limit)
    except (TypeError, ValueError):
        max_rows = 200
    if max_rows <= 0:
        max_rows = 200
    elif max_rows > 1000:
        max_rows = 1000
    sql = "SELECT * FROM bookings WHERE shop_id = ?"
    if not include_cancelled:
        sql += " AND status != 'cancelled'"
    sql += " ORDER BY booking_date DESC, booking_time DESC LIMIT ?"
    with _connect() as conn:
        rows = conn.execute(sql, (str(shop_id).lower(), max_rows)).fetchall()
        return [dict(row) for row in rows]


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


COMMITS_RULES_VERSION = os.getenv("COMMITS_RULES_VERSION", "2026-12-02.1")


def _canon_json(value) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def _commit_hash(prev_state, new_state, rules_version: str) -> str:
    head = "NULL" if prev_state is None else _canon_json(prev_state)
    payload = "|".join([head, _canon_json(new_state), str(rules_version)])
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def append_commit(
    stream_id: str,
    actor_type: str,
    actor_id: str,
    action: str,
    new_state: dict,
    prev_state=None,
    intent_payload=None,
    rules_version: str = "",
    idempotency_key: str = "",
    rag_source_ids=None,
) -> tuple:
    """Append one commit to the ledger.

    Returns (commit_id, state) where state is 'new' or 'replayed'.
    Raises on constraint violations. Never updates or deletes.
    """
    version = rules_version or COMMITS_RULES_VERSION
    digest = _commit_hash(prev_state, new_state, version)
    key = idempotency_key or hashlib.sha256(
        "|".join([str(stream_id), str(action), digest]).encode("utf-8")
    ).hexdigest()
    with _connect() as conn:
        seen = conn.execute(
            "SELECT commit_id FROM appointment_commits WHERE idempotency_key = ?",
            (key,),
        ).fetchone()
        if seen is not None:
            return seen["commit_id"], "replayed"
        parent = conn.execute(
            "SELECT commit_id FROM appointment_commits WHERE stream_id = ?"
            " ORDER BY rowid DESC LIMIT 1",
            (str(stream_id),),
        ).fetchone()
        commit_id = uuid.uuid4().hex
        conn.execute(
            "INSERT INTO appointment_commits ("
            "commit_id, parent_commit_id, stream_id, actor_type, actor_id, action,"
            " prev_state, new_state, intent_payload, validation_hash, rules_version,"
            " idempotency_key, rag_source_ids) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                commit_id,
                parent["commit_id"] if parent else None,
                str(stream_id),
                actor_type,
                actor_id,
                action,
                None if prev_state is None else _canon_json(prev_state),
                _canon_json(new_state),
                None if intent_payload is None else _canon_json(intent_payload),
                digest,
                version,
                key,
                json.dumps(rag_source_ids or [], ensure_ascii=False),
            ),
        )
        return commit_id, "new"


def latest_commit(stream_id: str):
    with _connect() as conn:
        row = conn.execute(
            "SELECT * FROM appointment_commits WHERE stream_id = ? ORDER BY rowid DESC LIMIT 1",
            (str(stream_id),),
        ).fetchone()
        return dict(row) if row else None


def commit_count(stream_id: str = "") -> int:
    with _connect() as conn:
        if stream_id:
            row = conn.execute(
                "SELECT COUNT(*) AS n FROM appointment_commits WHERE stream_id = ?",
                (str(stream_id),),
            ).fetchone()
        else:
            row = conn.execute("SELECT COUNT(*) AS n FROM appointment_commits").fetchone()
        return int(row["n"])



_APPOINTMENT_STREAM = SqliteDict("appointment_stream")


def stream_id_for(shop_id: str, user_id: str) -> str:
    """Return the ledger stream_id for one (shop, user) pair.

    Sprint 1 rule: a customer has at most one active stream, so a reschedule
    keeps lineage even though booking_uid changes (uid hashes date and time).
    """
    key = (str(shop_id).lower(), str(user_id))
    existing = _APPOINTMENT_STREAM.get(key)
    if existing:
        return str(existing)
    stream_id = uuid.uuid4().hex
    _APPOINTMENT_STREAM[key] = stream_id
    return stream_id


def cancel_booking(shop_id: str, user_id: str, today: str = "") -> dict | None:
    """Cancel the nearest future booking of this user.

    Returns the cancelled row (status already 'cancelled') or None when the
    user has no upcoming booking. Cancelled rows stay in the table so the
    ledger and the sheet can be reconciled; _slot_taken ignores them.
    """
    day = (today or "").strip() or datetime.now(_THAI_TZ).date().isoformat()
    with _connect() as conn:
        row = conn.execute(
            "SELECT * FROM bookings WHERE shop_id = ? AND user_id = ?"
            " AND status != 'cancelled' AND booking_date >= ?"
            " ORDER BY booking_date, booking_time LIMIT 1",
            (str(shop_id).lower(), str(user_id), day),
        ).fetchone()
        if row is None:
            return None
        conn.execute(
            "UPDATE bookings SET status = 'cancelled' WHERE booking_uid = ?",
            (row["booking_uid"],),
        )
        out = dict(row)
        out["status"] = "cancelled"
        return out
