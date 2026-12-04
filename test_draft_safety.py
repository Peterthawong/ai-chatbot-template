"""Draft safety: never rebuild a booking draft from recap text.

Test 1 replays the prod incident: the model reply was cut before the
[BOOKING_DRAFT] tag, the recap held a summary, and "confirm" must NOT book.
Test 2 proves the [BOOKING_DRAFT] tag path still books exactly what the tag says.
Test 3 proves AI_MAX_TOKENS is read on every call (helper only, no API call).

Run: python test_draft_safety.py
"""

import asyncio
import json
import os
import tempfile
from datetime import datetime, timedelta
from unittest.mock import patch

fd, path = tempfile.mkstemp(suffix=".db")
os.close(fd)
os.environ["BOOKING_DB_PATH"] = path
os.environ.pop("BOOKING_SINK", None)
os.environ["SHADOW_COMMITS"] = "0"
os.environ.pop("AI_MAX_TOKENS", None)

import db
import ai_agent as A

db.init_db()

RESULTS = []


def safe(value, limit=220):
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


SHOP = "draftshop"
CFG = {
    "shop_id": SHOP,
    "shop_name": "DraftShop",
    "apps_script_url": "https://example.invalid/exec",
    "enable_booking": True,
}

CONFIRM = "ยืนยัน"

REAL_CLAIM = db.claim_booking
CLAIM_CALLS = []
CLAIM_RESULTS = []


def tracking_claim(shop_id, user_id, booking):
    CLAIM_CALLS.append((shop_id, user_id, dict(booking)))
    result = REAL_CLAIM(shop_id, user_id, booking)
    CLAIM_RESULTS.append(result)
    return result


def reset_claims():
    CLAIM_CALLS.clear()
    CLAIM_RESULTS.clear()


def future_iso(days):
    return (datetime.now(A.THAI_TZ).date() + timedelta(days=days)).isoformat()


def thai_display(iso_date):
    return A._thai_date_text(A._parse_booking_date(iso_date))


def run_confirm(user_id):
    with patch.object(db, "claim_booking", side_effect=tracking_claim):
        with patch.object(A, "save_booking_to_sheets", return_value=True) as sheet:
            reply, alert, handover = asyncio.run(A.ask_shop_ai(CFG, user_id, CONFIRM))
    return reply, alert, handover, sheet


# --- Test 1: no tag in the last model reply -> must not book ------------------
USER_NO_TAG = "U-no-tag"
KEY_NO_TAG = (SHOP, USER_NO_TAG)

OLD_USER_TEXT = "สวัสดีค่ะ ชื่อ ทดสอบ สาม เบอร์ 0812340000"

NO_TAG_DATE = future_iso(20)
NO_TAG_MODEL_TEXT = (
    "สรุปการจองค่ะ\n"
    "- ชื่อผู้รับบริการ: คุณสมชาย ใจดี\n"
    "- เบอร์โทรศัพท์: 081-234-4567\n"
    "- บริการ: ฟอกสีฟัน\n"
    "- วันที่: %s\n"
    "- เวลา: 16:00 น." % thai_display(NO_TAG_DATE)
)


def test_1_recap_must_not_book():
    A.PENDING_BOOKINGS.pop(KEY_NO_TAG, None)
    A.SLOT_BLOCKED.pop(KEY_NO_TAG, None)
    A.CHAT_HISTORIES[KEY_NO_TAG] = [
        {"role": "user", "text": OLD_USER_TEXT},
        {"role": "model", "text": NO_TAG_MODEL_TEXT},
    ]
    reset_claims()

    reply, alert, handover, sheet = run_confirm(USER_NO_TAG)

    claimed = CLAIM_CALLS[0][2] if CLAIM_CALLS else {}
    check("no tag: db.claim_booking not called", len(CLAIM_CALLS) == 0, claimed)
    check("no tag: save_booking_to_sheets not called", sheet.call_count == 0, sheet.call_args)
    check("no tag: customer gets _MSG_NO_DRAFT", reply == A._MSG_NO_DRAFT, reply)
    check("no tag: no booking row written", len(db.list_bookings(SHOP)) == 0, db.list_bookings(SHOP))
    check("no tag: draft not stored", KEY_NO_TAG not in A.PENDING_BOOKINGS, list(A.PENDING_BOOKINGS.keys()))


# --- Test 2: valid tag -> book exactly the tag data ---------------------------
USER_TAG = "U-tag"
KEY_TAG = (SHOP, USER_TAG)
TAG_DATE = future_iso(31)
TAG_DRAFT = {
    "customer_name": "คุณสมหญิง ดีงาม",
    "phone": "0891234567",
    "service_name": "ขูดหินปูน",
    "booking_date": TAG_DATE,
    "booking_time": "10:30",
    "note": "-",
}
TAG_MODEL_TEXT = "รายละเอียดการจองค่ะ\n[BOOKING_DRAFT:" + json.dumps(TAG_DRAFT, ensure_ascii=False) + "]"


def test_2_tag_books_tag_data():
    A.PENDING_BOOKINGS.pop(KEY_TAG, None)
    A.SLOT_BLOCKED.pop(KEY_TAG, None)
    A.CHAT_HISTORIES[KEY_TAG] = [
        {"role": "user", "text": "ขอจองคิวขูดหินปูนค่ะ"},
        {"role": "model", "text": TAG_MODEL_TEXT},
    ]
    reset_claims()

    reply, alert, handover, sheet = run_confirm(USER_TAG)

    check("tag: db.claim_booking called once", len(CLAIM_CALLS) == 1, CLAIM_CALLS)
    check("tag: save_booking_to_sheets called once", sheet.call_count == 1, sheet.call_count)

    claimed = CLAIM_CALLS[0][2] if CLAIM_CALLS else {}
    check("tag: claim customer_name", claimed.get("customer_name") == TAG_DRAFT["customer_name"], claimed.get("customer_name"))
    check("tag: claim phone", claimed.get("phone") == TAG_DRAFT["phone"], claimed.get("phone"))
    check("tag: claim service_name not swapped", claimed.get("service_name") == TAG_DRAFT["service_name"], claimed.get("service_name"))
    check("tag: claim booking_date", claimed.get("booking_date") == TAG_DRAFT["booking_date"], claimed.get("booking_date"))
    check("tag: claim booking_time", claimed.get("booking_time") == TAG_DRAFT["booking_time"], claimed.get("booking_time"))

    kwargs = sheet.call_args.kwargs if sheet.call_count else {}
    check("tag: sheet customer_name", kwargs.get("customer_name") == TAG_DRAFT["customer_name"], kwargs.get("customer_name"))
    check("tag: sheet phone", kwargs.get("phone") == TAG_DRAFT["phone"], kwargs.get("phone"))
    check("tag: sheet service_name", kwargs.get("service_name") == TAG_DRAFT["service_name"], kwargs.get("service_name"))
    check("tag: sheet booking_date", kwargs.get("booking_date") == TAG_DRAFT["booking_date"], kwargs.get("booking_date"))
    check("tag: sheet booking_time", kwargs.get("booking_time") == TAG_DRAFT["booking_time"], kwargs.get("booking_time"))

    row = db.get_booking(CLAIM_RESULTS[0][0]) if CLAIM_RESULTS else None
    check("tag: stored row customer_name", row is not None and row["customer_name"] == TAG_DRAFT["customer_name"], row)
    check("tag: stored row phone", row is not None and row["phone"] == TAG_DRAFT["phone"], row)
    check("tag: stored row service_name", row is not None and row["service_name"] == TAG_DRAFT["service_name"], row)
    check("tag: stored row booking_date", row is not None and row["booking_date"] == TAG_DRAFT["booking_date"], row)
    check("tag: stored row booking_time", row is not None and row["booking_time"] == TAG_DRAFT["booking_time"], row)

    expected = A._MSG_OK_CUSTOMER % {"shop": CFG["shop_name"], "summary": A._booking_summary(TAG_DRAFT)}
    check("tag: customer gets success summary", reply == expected, reply)
    check("tag: draft cleared", KEY_TAG not in A.PENDING_BOOKINGS, list(A.PENDING_BOOKINGS.keys()))


# --- Test 3: AI_MAX_TOKENS is read on every call ------------------------------
def max_tokens_value():
    helper = getattr(A, "_ai_max_tokens", None)
    if helper is None:
        return None
    return helper()


def test_3_max_tokens_env():
    check("tokens: helper exists", hasattr(A, "_ai_max_tokens"), list(dir(A))[:5])

    os.environ["AI_MAX_TOKENS"] = "900"
    check("tokens: env 900 -> 900", max_tokens_value() == 900, max_tokens_value())

    os.environ["AI_MAX_TOKENS"] = "abc"
    check("tokens: junk -> 1200", max_tokens_value() == 1200, max_tokens_value())

    os.environ.pop("AI_MAX_TOKENS", None)
    check("tokens: unset -> 1200", max_tokens_value() == 1200, max_tokens_value())

    os.environ["AI_MAX_TOKENS"] = "0"
    check("tokens: 0 -> 1200", max_tokens_value() == 1200, max_tokens_value())

    os.environ["AI_MAX_TOKENS"] = "700"
    check("tokens: re-read on every call", max_tokens_value() == 700, max_tokens_value())
    os.environ.pop("AI_MAX_TOKENS", None)


test_1_recap_must_not_book()
test_2_tag_books_tag_data()
test_3_max_tokens_env()

for suffix in ("", "-wal", "-shm"):
    try:
        os.unlink(path + suffix)
    except OSError:
        pass

failed = RESULTS.count(False)
print("")
print("TOTAL: %d checks, %d failed" % (len(RESULTS), failed))
raise SystemExit(1 if failed else 0)
