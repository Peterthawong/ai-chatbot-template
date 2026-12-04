"""propose_booking fixes: stale-draft cleanup on retry and note length cap.

F1: when the model answers a "please change my data" turn with a summary that
    has no tool call and no [BOOKING_DRAFT] tag, the code sends _MSG_PROPOSE_RETRY.
    The previous draft must be dropped in that same turn, otherwise the next
    "ยืนยัน" commits the stale draft.
F2: a note longer than 200 characters is truncated (not treated as a bad field).

Run: .venv\\Scripts\\python.exe test_propose_fix.py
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
os.environ["AI_PROVIDER_ORDER"] = "groq"
os.environ.pop("AI_BOOKING_TOOL", None)
os.environ.pop("AI_MAX_TOKENS", None)

import db
import ai_agent as A

db.init_db()

RESULTS = []
REQUESTS = []
NEXT_PAYLOAD = {"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}]}


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self.payload


class FakeAsyncClient:
    def __init__(self, *args, **kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc_info):
        return False

    async def post(self, url, headers=None, json=None):
        REQUESTS.append({"url": url, "json": json, "headers": headers})
        return FakeResponse(NEXT_PAYLOAD)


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


def msg(name):
    return getattr(A, name, "<missing %s>" % name)


def set_payload(payload):
    global NEXT_PAYLOAD
    NEXT_PAYLOAD = payload


SHOP = "proposefixshop"
CFG = {
    "shop_id": SHOP,
    "shop_name": "ProposeFixShop",
    "apps_script_url": "https://example.invalid/exec",
    "enable_booking": True,
    "groq_api_key": "test-groq-key",
}

TODAY = datetime.now(A.THAI_TZ).date()
FUTURE_ISO = (TODAY + timedelta(days=20)).isoformat()


def groq_payload(content, tool_calls=None, finish_reason="stop"):
    message = {"content": content}
    if tool_calls is not None:
        message["tool_calls"] = tool_calls
    return {"choices": [{"message": message, "finish_reason": finish_reason}]}


def tool_call(args, call_id="call_1"):
    return {
        "id": call_id,
        "type": "function",
        "function": {
            "name": "propose_booking",
            "arguments": json.dumps(args, ensure_ascii=False),
        },
    }


def expected_propose_reply(draft):
    return msg("_MSG_PROPOSE_INTRO") + "\n\n" + A._booking_summary(draft) + "\n\n" + msg("_MSG_PROPOSE_ASK_CONFIRM")


def reset_user(user_id):
    key = (SHOP, user_id)
    A.PENDING_BOOKINGS.pop(key, None)
    A.SLOT_BLOCKED.pop(key, None)
    return key


def draft_matches(stored, expected):
    if not isinstance(stored, dict):
        return False
    return all(stored.get(field) == value for field, value in expected.items())


# --- F1: retry turn must drop the old draft --------------------------------
OLD_DRAFT = {
    "customer_name": "คุณลูกค้า เก่า",
    "phone": "0811111111",
    "service_name": "ขูดหินปูน",
    "booking_date": FUTURE_ISO,
    "booking_time": "16:00",
    "note": "-",
}

F1_MODEL_TEXT = (
    "สรุปการจองที่แก้ไขค่ะ\n"
    "ชื่อ: คุณลูกค้า ใหม่\n"
    "เบอร์โทร: 0899999999\n"
    "บริการ: ขูดหินปูน\n"
    "วันที่: " + FUTURE_ISO + "\n"
    "เวลา 17:00 น.\n"
    "กรุณาพิมพ์ ยืนยัน"
)

CLAIM_CALLS = []


def tracking_claim(shop_id, user_id, booking):
    CLAIM_CALLS.append(dict(booking))
    return ("uid-test", "new")


def test_f1_retry_clears_stale_draft():
    user = "U-f1"
    key = reset_user(user)
    A.PENDING_BOOKINGS[key] = dict(OLD_DRAFT)
    CLAIM_CALLS.clear()

    with patch("httpx.AsyncClient", FakeAsyncClient), \
            patch.object(db, "claim_booking", side_effect=tracking_claim), \
            patch.object(A, "save_booking_to_sheets", return_value=True) as sheet:
        # Turn 1: customer asks to change the time, model recaps without a tag.
        set_payload(groq_payload(F1_MODEL_TEXT))
        reply1, alert1, handover1 = asyncio.run(
            A.ask_shop_ai(CFG, user, "ขอแก้เวลาเป็น 17:00 ค่ะ")
        )

        check("F1: retry message", reply1 == msg("_MSG_PROPOSE_RETRY"), reply1)
        check("F1: stale draft cleared", key not in A.PENDING_BOOKINGS, A.PENDING_BOOKINGS.get(key))
        check("F1: no claim on retry turn", CLAIM_CALLS == [], CLAIM_CALLS)
        check("F1: no sheet on retry turn", sheet.call_count == 0, sheet.call_count)

        # Turn 2: plain "ยืนยัน" must find no draft and must not commit.
        set_payload(groq_payload("ไม่ถูกเรียก"))
        reply2, alert2, handover2 = asyncio.run(A.ask_shop_ai(CFG, user, "ยืนยัน"))

        check("F1: no draft reply", reply2 == msg("_MSG_NO_DRAFT"), reply2)
        check("F1: claim not called after confirm", CLAIM_CALLS == [], CLAIM_CALLS)
        check("F1: sheet not called after confirm", sheet.call_count == 0, sheet.call_count)
        check("F1: still no draft", key not in A.PENDING_BOOKINGS, A.PENDING_BOOKINGS.get(key))


# --- F2: note longer than 200 chars is truncated ---------------------------
LONG_NOTE = "ก" * 500
F2_ARGS = {
    "customer_name": "คุณทดสอบ ยาว",
    "phone": "0891234567",
    "service_name": "อุดฟัน",
    "booking_date": FUTURE_ISO,
    "booking_time": "13:45",
    "note": LONG_NOTE,
}
F2_EXPECTED = dict(F2_ARGS, note="ก" * 200)


def test_f2_long_note_truncated():
    user = "U-f2"
    key = reset_user(user)

    with patch("httpx.AsyncClient", FakeAsyncClient), \
            patch.object(A, "save_booking_to_sheets", return_value=True):
        set_payload(groq_payload("รับทราบค่ะ", [tool_call(F2_ARGS)], "tool_calls"))
        reply, alert, handover = asyncio.run(A.ask_shop_ai(CFG, user, "จองคิวค่ะ"))

    stored = A.PENDING_BOOKINGS.get(key) or {}
    note = stored.get("note", "")

    check("F2: draft stored", key in A.PENDING_BOOKINGS, stored)
    check("F2: note is text", isinstance(note, str), type(note))
    check(
        "F2: note at most 200 chars",
        isinstance(note, str) and len(note) <= 200,
        len(note) if isinstance(note, str) else note,
    )
    check("F2: note keeps first 200 chars", note == "ก" * 200, note[:20] if isinstance(note, str) else note)
    check("F2: name kept", stored.get("customer_name") == F2_ARGS["customer_name"], stored.get("customer_name"))
    check("F2: phone kept", stored.get("phone") == F2_ARGS["phone"], stored.get("phone"))
    check("F2: service kept", stored.get("service_name") == F2_ARGS["service_name"], stored.get("service_name"))
    check("F2: date kept", stored.get("booking_date") == F2_ARGS["booking_date"], stored.get("booking_date"))
    check("F2: time kept", stored.get("booking_time") == F2_ARGS["booking_time"], stored.get("booking_time"))
    check("F2: code-built reply", reply == expected_propose_reply(F2_EXPECTED), reply)
    check("F2: note overflow not shown", "ก" * 201 not in reply, reply)
    check("F2: no bad-field reply", msg("_MSG_PROPOSE_BAD_FIELD") not in reply, reply)


test_f1_retry_clears_stale_draft()
test_f2_long_note_truncated()

for suffix in ("", "-wal", "-shm"):
    try:
        os.unlink(path + suffix)
    except OSError:
        pass

failed = RESULTS.count(False)
print("")
print("TOTAL: %d checks, %d failed" % (len(RESULTS), failed))
raise SystemExit(1 if failed else 0)
