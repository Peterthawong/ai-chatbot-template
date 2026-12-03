import asyncio
import os
import tempfile
from datetime import datetime, timedelta
from unittest.mock import patch

fd, path = tempfile.mkstemp(suffix=".db")
os.close(fd)
os.environ["BOOKING_DB_PATH"] = path
os.environ["SHADOW_COMMITS"] = "1"

import db
import ai_agent as A

db.init_db()

SHOP = "cancelshop"
USER = "U-cancel"
CFG = {
    "shop_id": SHOP,
    "shop_name": "CancelShop",
    "apps_script_url": "https://example.invalid/exec",
}
FUTURE = (datetime.now(A.THAI_TZ).date() + timedelta(days=20)).isoformat()
LATER = (datetime.now(A.THAI_TZ).date() + timedelta(days=40)).isoformat()
KEY = (SHOP, USER)

RESULTS = []


def check(label, ok, detail=""):
    RESULTS.append(bool(ok))
    line = ("PASS  " if ok else "FAIL  ") + label
    if not ok:
        line += "   <- " + repr(detail)[:70]
    print(line)


def draft(date, time="09:00"):
    return {
        "customer_name": "Cancel Me",
        "phone": "0891112222",
        "service_name": "Cleaning",
        "booking_date": date,
        "booking_time": time,
        "note": "-",
    }


def actions_of(stream):
    with db._connect() as conn:
        rows = conn.execute(
            "SELECT action FROM appointment_commits WHERE stream_id = ? ORDER BY rowid",
            (stream,),
        ).fetchall()
    return [r["action"] for r in rows]


uid_near, st_near = db.claim_booking(SHOP, USER, draft(FUTURE, "09:00"))
check("seed: near booking created", st_near == "new", st_near)
uid_far, st_far = db.claim_booking(SHOP, USER, draft(LATER, "11:00"))
check("seed: later booking created", st_far == "new", st_far)
check("seed: two pending rows", db.pending_count(SHOP) == 2, db.pending_count(SHOP))

with patch.object(A, "cancel_booking_in_sheets", return_value=False) as m:
    reply, alert = asyncio.run(A._cancel_booking(CFG, KEY, USER))
check("cancel: sheet helper called", m.call_count == 1, m.call_count)
check("cancel: customer told ok", reply.startswith(A._MSG_CANCEL_OK_CUSTOMER.split("%")[0].strip()[:12]), reply[:40])
check("cancel: admin told to delete row", A._MSG_CANCEL_SHEET_FAIL in (alert or ""), (alert or "")[:60])

row_near = db.get_booking(uid_near)
check("cancel: nearest row cancelled", row_near is not None and row_near["status"] == "cancelled", row_near and row_near["status"])
row_far = db.get_booking(uid_far)
check("cancel: later row untouched", row_far is not None and row_far["status"] == "pending_sync", row_far and row_far["status"])

stream = db.stream_id_for(SHOP, USER)
check("cancel: ledger has CANCEL", "CANCEL" in actions_of(stream), actions_of(stream))

slot = draft(FUTURE, "09:00")
slot["customer_name"] = "Other Person"
slot["phone"] = "0893334444"
uid_other, st_other = db.claim_booking(SHOP, "U-other", slot)
check("cancel: freed slot bookable", st_other == "new", st_other)

uid_back, st_back = db.claim_booking(SHOP, USER, draft(FUTURE, "09:00"))
check("cancel: user re-booking blocked", st_back == "slot_taken", st_back)

reply_none, alert_none = asyncio.run(A._cancel_booking(CFG, ("x", "y"), "U-nobody"))
check("cancel: no booking message", reply_none == A._MSG_CANCEL_NONE_CUSTOMER, reply_none[:40])
check("cancel: no booking no alert", alert_none is None, alert_none)

with patch.object(A, "cancel_booking_in_sheets", return_value=True) as m2:
    reply2, alert2 = asyncio.run(A._cancel_booking(CFG, (SHOP, "U-other"), "U-other"))
check("cancel ok: helper called", m2.call_count == 1, m2.call_count)
check("cancel ok: no manual-delete note", A._MSG_CANCEL_SHEET_FAIL not in (alert2 or ""), (alert2 or "")[:60])


# --- shadow counter ----------------------------------------------------------
def reset_counter():
    A._SHADOW_COMMITS_COUNTER["ok"] = 0
    A._SHADOW_COMMITS_COUNTER["error"] = 0


def counter():
    return dict(A._SHADOW_COMMITS_COUNTER)


# 1) shadow on: a written CANCEL row moves both the counter and the ledger
os.environ["SHADOW_COMMITS"] = "1"
db.claim_booking(SHOP, "U-counter-on", draft(FUTURE, "15:00"))
reset_counter()
total_before = db.commit_count()
with patch.object(A, "cancel_booking_in_sheets", return_value=True):
    asyncio.run(A._cancel_booking(CFG, (SHOP, "U-counter-on"), "U-counter-on"))
snap, total_delta = counter(), db.commit_count() - total_before
check(
    "counter shadow on: ok +1, error 0, ledger +1",
    snap == {"ok": 1, "error": 0} and total_delta == 1,
    "%s ledger_delta=%d" % (snap, total_delta),
)

# 2) shadow off: the cancel still happens but nothing moves
os.environ["SHADOW_COMMITS"] = "0"
db.claim_booking(SHOP, "U-counter-off", draft(FUTURE, "16:00"))
reset_counter()
total_before = db.commit_count()
with patch.object(A, "cancel_booking_in_sheets", return_value=True):
    asyncio.run(A._cancel_booking(CFG, (SHOP, "U-counter-off"), "U-counter-off"))
snap, total_delta = counter(), db.commit_count() - total_before
check(
    "counter shadow off: no movement, no ledger row",
    snap == {"ok": 0, "error": 0} and total_delta == 0,
    "%s ledger_delta=%d" % (snap, total_delta),
)

# 3) append raises: only the error counter moves
os.environ["SHADOW_COMMITS"] = "1"
db.claim_booking(SHOP, "U-counter-raise", draft(FUTURE, "17:00"))
reset_counter()
total_before = db.commit_count()
with patch.object(A, "cancel_booking_in_sheets", return_value=True):
    with patch.object(A, "_shadow_commit_row", side_effect=RuntimeError("boom")):
        asyncio.run(A._cancel_booking(CFG, (SHOP, "U-counter-raise"), "U-counter-raise"))
snap, total_delta = counter(), db.commit_count() - total_before
check(
    "counter append raises: error +1, ok 0, ledger unchanged",
    snap == {"ok": 0, "error": 1} and total_delta == 0,
    "%s ledger_delta=%d" % (snap, total_delta),
)

# 4) no upcoming booking: returns before the shadow block, so nothing moves
reset_counter()
total_before = db.commit_count()
asyncio.run(A._cancel_booking(CFG, (SHOP, "U-counter-none"), "U-counter-none"))
snap, total_delta = counter(), db.commit_count() - total_before
check(
    "counter no booking: no movement",
    snap == {"ok": 0, "error": 0} and total_delta == 0,
    "%s ledger_delta=%d" % (snap, total_delta),
)

# --- BOOKING_SINK=db: cancel must not call the sheet ------------------------
os.environ["BOOKING_SINK"] = "db"
db.claim_booking(SHOP, "U-sink-db", draft(FUTURE, "18:00"))
try:
    with patch.object(A, "cancel_booking_in_sheets", return_value=True) as m_sink:
        reply_sink, alert_sink = asyncio.run(
            A._cancel_booking(CFG, (SHOP, "U-sink-db"), "U-sink-db")
        )
finally:
    os.environ.pop("BOOKING_SINK", None)
check("sink db cancel: sheet helper not called", m_sink.call_count == 0, m_sink.call_count)
check(
    "sink db cancel: customer told ok",
    reply_sink.startswith(A._MSG_CANCEL_OK_CUSTOMER.split("%")[0].strip()[:12]),
    reply_sink[:40],
)
check(
    "sink db cancel: no manual-delete note",
    A._MSG_CANCEL_SHEET_FAIL not in (alert_sink or ""),
    (alert_sink or "")[:60],
)

os.environ["SHADOW_COMMITS"] = "0"
os.unlink(path)

failed = RESULTS.count(False)
print("")
print("TOTAL: %d checks, %d failed" % (len(RESULTS), failed))
raise SystemExit(1 if failed else 0)
