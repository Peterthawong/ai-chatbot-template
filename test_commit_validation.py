"""Commit-time draft validation: _commit_booking must reject a bad draft.

Prod incident: the customer sent the phone "12345". The draft was rejected by
_validate_propose_draft, but the tag stayed in the latest model message, so the
next "ยืนยัน" let _ensure_draft rebuild it and _commit_booking (date/time checks
only) booked it, wrote the sheet and told the customer it succeeded.

Every case runs the real ask_shop_ai fast path with a temp SQLite DB
(tempfile.mkstemp only). HTTP, DB claim and Sheets are mocked; no live API.

Run: python test_commit_validation.py
"""

import asyncio
import json
import os
import tempfile
from datetime import datetime, timedelta
from unittest.mock import Mock, patch

fd, path = tempfile.mkstemp(suffix=".db")
os.close(fd)
os.environ["BOOKING_DB_PATH"] = path
os.environ.pop("BOOKING_SINK", None)
os.environ["SHADOW_COMMITS"] = "0"
os.environ["AI_PROVIDER_ORDER"] = "groq"
os.environ.pop("BOOKING_DATE_GUARD", None)

import db
import ai_agent as A

db.init_db()

RESULTS = []


def safe(value, limit=260):
    text = repr(value)
    if len(text) > limit:
        text = text[:limit] + "..."
    return text.encode("ascii", "backslashreplace").decode("ascii")


def check(label, ok, detail=""):
    ok = bool(ok)
    RESULTS.append(ok)
    line = ("PASS  " if ok else "FAIL  ") + label
    if not ok:
        line += "   <- " + safe(detail)
    print(line)


def msg(name):
    return getattr(A, name, "<missing %s>" % name)


TODAY = datetime.now(A.THAI_TZ).date()
FUTURE = (TODAY + timedelta(days=10)).isoformat()
PAST = (TODAY - timedelta(days=3)).isoformat()

BASE_DRAFT = {
    "customer_name": "สมหญิง ใจดี",
    "phone": "0812345678",
    "service_name": "ขูดหินปูน",
    "booking_date": FUTURE,
    "booking_time": "09:30",
    "note": "-",
}


def cfg_for(shop_id):
    return {
        "shop_id": shop_id,
        "shop_name": "CommitVal " + shop_id,
        "apps_script_url": "https://example.invalid/exec",
        "enable_booking": True,
        "groq_api_key": "test-groq-key",
    }


def reset(key):
    A.PENDING_BOOKINGS.pop(key, None)
    A.SLOT_BLOCKED.pop(key, None)
    A.CHAT_HISTORIES.pop(key, None)


def run_confirm(cfg, user_id, claim, sheet, message="ยืนยัน"):
    with patch.object(db, "claim_booking", claim), patch.object(A, "save_booking_to_sheets", sheet):
        reply, alert, handover = asyncio.run(A.ask_shop_ai(cfg, user_id, message))
    return reply, alert, handover


def bad_field_reply(field):
    return msg("_MSG_PROPOSE_BAD_FIELD") % {"field": field}


# --- V1: the prod incident ---------------------------------------------------
V1_DRAFT = {
    "booking_date": FUTURE,
    "booking_time": "11:00",
    "customer_name": "สมชาย ทดสอบ",
    "phone": "12345",
    "service_name": "ฟอกสีฟัน",
}


def test_v1_tag_recovered_then_rejected():
    shop = "commitval-v1"
    cfg = cfg_for(shop)
    user = "U-v1"
    key = (shop, user)
    reset(key)
    A.CHAT_HISTORIES[key] = [
        {"role": "model", "text": "[BOOKING_DRAFT:" + json.dumps(V1_DRAFT, ensure_ascii=False) + "]"}
    ]
    claim = Mock(wraps=db.claim_booking)
    sheet = Mock(return_value=True)

    reply1, alert1, handover1 = run_confirm(cfg, user, claim, sheet)
    rows1 = db.list_bookings(shop)

    check("V1: db.claim_booking not called", claim.call_count == 0, claim.call_args)
    check("V1: save_booking_to_sheets not called", sheet.call_count == 0, sheet.call_args)
    check("V1: customer told phone is wrong", reply1 == bad_field_reply("เบอร์โทร"), reply1)
    check("V1: no booking row", len(rows1) == 0, rows1)
    check("V1: draft cleared", key not in A.PENDING_BOOKINGS, A.PENDING_BOOKINGS.get(key))

    reply2, alert2, handover2 = run_confirm(cfg, user, claim, sheet)
    rows2 = db.list_bookings(shop)

    check("V1: second confirm says no draft", reply2 == msg("_MSG_NO_DRAFT"), reply2)
    check("V1: claim still not called after second confirm", claim.call_count == 0, claim.call_args)
    check("V1: sheet still not called after second confirm", sheet.call_count == 0, sheet.call_args)
    check("V1: still no booking row", len(rows2) == 0, rows2)


# --- V2: bad draft sitting in PENDING_BOOKINGS ------------------------------
def test_v2_pending_bad_draft_rejected():
    shop = "commitval-v2"
    cfg = cfg_for(shop)
    user = "U-v2"
    key = (shop, user)
    reset(key)
    draft = dict(V1_DRAFT)
    A.PENDING_BOOKINGS[key] = draft
    A.CHAT_HISTORIES[key] = []
    claim = Mock(wraps=db.claim_booking)
    sheet = Mock(return_value=True)

    reply1, alert1, handover1 = run_confirm(cfg, user, claim, sheet)
    rows1 = db.list_bookings(shop)

    check("V2: db.claim_booking not called", claim.call_count == 0, claim.call_args)
    check("V2: save_booking_to_sheets not called", sheet.call_count == 0, sheet.call_args)
    check("V2: customer told phone is wrong", reply1 == bad_field_reply("เบอร์โทร"), reply1)
    check("V2: no booking row", len(rows1) == 0, rows1)
    check("V2: draft cleared", key not in A.PENDING_BOOKINGS, A.PENDING_BOOKINGS.get(key))

    reply2, alert2, handover2 = run_confirm(cfg, user, claim, sheet)
    check("V2: second confirm says no draft", reply2 == msg("_MSG_NO_DRAFT"), reply2)
    check("V2: claim still not called after second confirm", claim.call_count == 0, claim.call_args)
    check("V2: sheet still not called after second confirm", sheet.call_count == 0, sheet.call_args)


# --- V3: short name and empty service are rejected at commit time -----------
def test_v3_name_and_service_rejected():
    cases = [
        ("V3a", "commitval-v3a", "U-v3a", dict(BASE_DRAFT, customer_name="ก"), "ชื่อ", "name"),
        ("V3b", "commitval-v3b", "U-v3b", dict(BASE_DRAFT, service_name=""), "บริการ", "service"),
    ]
    for label, shop, user, draft, field, ascii_field in cases:
        cfg = cfg_for(shop)
        key = (shop, user)
        reset(key)
        A.PENDING_BOOKINGS[key] = draft
        A.CHAT_HISTORIES[key] = []
        claim = Mock(wraps=db.claim_booking)
        sheet = Mock(return_value=True)

        reply, alert, handover = run_confirm(cfg, user, claim, sheet)
        rows = db.list_bookings(shop)

        check(label + ": db.claim_booking not called", claim.call_count == 0, claim.call_args)
        check(label + ": save_booking_to_sheets not called", sheet.call_count == 0, sheet.call_args)
        check(label + ": customer told %s is wrong" % ascii_field, reply == bad_field_reply(field), reply)
        check(label + ": no booking row", len(rows) == 0, rows)
        check(label + ": draft cleared", key not in A.PENDING_BOOKINGS, A.PENDING_BOOKINGS.get(key))


# --- V4: a valid draft is committed exactly as stored (no normalisation) ----
def test_v4_valid_draft_committed_unchanged():
    shop = "commitval-v4"
    cfg = cfg_for(shop)
    user = "U-v4"
    key = (shop, user)
    reset(key)
    draft = {
        "customer_name": "สมหญิง ใจดี",
        "phone": "081-234-4567",
        "service_name": "ขูดหินปูน",
        "booking_date": FUTURE,
        "booking_time": "10:30",
        "note": "-",
    }
    A.PENDING_BOOKINGS[key] = dict(draft)
    A.CHAT_HISTORIES[key] = []
    claim = Mock(wraps=db.claim_booking)
    sheet = Mock(return_value=True)

    reply, alert, handover = run_confirm(cfg, user, claim, sheet)
    rows = db.list_bookings(shop)

    expected_reply = msg("_MSG_OK_CUSTOMER") % {"shop": cfg["shop_name"], "summary": A._booking_summary(draft)}
    check("V4: booking succeeds", reply == expected_reply, reply)
    check("V4: claim_booking called once", claim.call_count == 1, claim.call_count)
    check("V4: sheet called once", sheet.call_count == 1, sheet.call_count)
    check("V4: booking row written", len(rows) == 1, rows)
    check("V4: draft cleared after commit", key not in A.PENDING_BOOKINGS, A.PENDING_BOOKINGS.get(key))

    claimed = claim.call_args.args[2] if claim.call_count else {}
    for field, value in draft.items():
        check("V4: claim %s unchanged" % field, claimed.get(field) == value, claimed.get(field))

    kwargs = sheet.call_args.kwargs if sheet.call_count else {}
    for field, value in draft.items():
        check("V4: sheet %s unchanged" % field, kwargs.get(field) == value, kwargs.get(field))


# --- V5: a valid phone with a past date keeps the old date message ----------
def test_v5_past_date_keeps_old_reply():
    shop = "commitval-v5"
    cfg = cfg_for(shop)
    user = "U-v5"
    key = (shop, user)
    reset(key)
    draft = dict(BASE_DRAFT, phone="0812345678", booking_date=PAST)
    A.PENDING_BOOKINGS[key] = draft
    A.CHAT_HISTORIES[key] = []
    claim = Mock(wraps=db.claim_booking)
    sheet = Mock(return_value=True)

    reply, alert, handover = run_confirm(cfg, user, claim, sheet)
    rows = db.list_bookings(shop)

    parsed = A._parse_booking_date(PAST)
    expected = msg("_MSG_BAD_DATE_CUSTOMER") % {
        "date": A._thai_date_text(parsed),
        "today": A._thai_date_text(TODAY),
    }
    check("V5: bad-date reply unchanged", reply == expected, reply)
    check("V5: db.claim_booking not called", claim.call_count == 0, claim.call_args)
    check("V5: save_booking_to_sheets not called", sheet.call_count == 0, sheet.call_args)
    check("V5: no booking row", len(rows) == 0, rows)


# --- V6: bad phone wins over past date (field order) ------------------------
def test_v6_bad_phone_wins_over_past_date():
    shop = "commitval-v6"
    cfg = cfg_for(shop)
    user = "U-v6"
    key = (shop, user)
    reset(key)
    draft = dict(BASE_DRAFT, phone="12345", booking_date=PAST)
    A.PENDING_BOOKINGS[key] = draft
    A.CHAT_HISTORIES[key] = []
    claim = Mock(wraps=db.claim_booking)
    sheet = Mock(return_value=True)

    reply, alert, handover = run_confirm(cfg, user, claim, sheet)
    rows = db.list_bookings(shop)

    check("V6: phone rejection comes first", reply == bad_field_reply("เบอร์โทร"), reply)
    check("V6: db.claim_booking not called", claim.call_count == 0, claim.call_args)
    check("V6: save_booking_to_sheets not called", sheet.call_count == 0, sheet.call_args)
    check("V6: no booking row", len(rows) == 0, rows)
    check("V6: draft cleared", key not in A.PENDING_BOOKINGS, A.PENDING_BOOKINGS.get(key))


test_v1_tag_recovered_then_rejected()
test_v2_pending_bad_draft_rejected()
test_v3_name_and_service_rejected()
test_v4_valid_draft_committed_unchanged()
test_v5_past_date_keeps_old_reply()
test_v6_bad_phone_wins_over_past_date()

for suffix in ("", "-wal", "-shm"):
    try:
        os.unlink(path + suffix)
    except OSError:
        pass

failed = RESULTS.count(False)
print("")
print("TOTAL: %d checks, %d failed" % (len(RESULTS), failed))
raise SystemExit(1 if failed else 0)
