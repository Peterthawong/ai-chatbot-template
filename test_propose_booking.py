"""propose_booking tool: the code owns the draft and the customer summary.

The model calls a function instead of printing a [BOOKING_DRAFT] tag. The code
validates every field, stores the normalized draft and builds the recap text
itself, so a swapped recap in the model text can never reach the customer.

Run: python test_propose_booking.py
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


SHOP = "proposeshop"
CFG = {
    "shop_id": SHOP,
    "shop_name": "ProposeShop",
    "apps_script_url": "https://example.invalid/exec",
    "enable_booking": True,
    "groq_api_key": "test-groq-key",
}

TODAY = datetime.now(A.THAI_TZ).date()
FUTURE = TODAY + timedelta(days=20)
FUTURE_ISO = FUTURE.isoformat()
PAST_ISO = (TODAY - timedelta(days=2)).isoformat()


def future_iso(days):
    return (TODAY + timedelta(days=days)).isoformat()


def tool_call(args, broken=False, name="propose_booking", call_id="call_1"):
    arguments = args if isinstance(args, str) else json.dumps(args, ensure_ascii=False)
    return {
        "id": call_id,
        "type": "function",
        "function": {"name": name, "arguments": arguments},
    }


def groq_payload(content, tool_calls=None, finish_reason="stop"):
    message = {"content": content}
    if tool_calls is not None:
        message["tool_calls"] = tool_calls
    return {"choices": [{"message": message, "finish_reason": finish_reason}]}


def run_chat(user_id, message, payload, cfg=None):
    global NEXT_PAYLOAD
    NEXT_PAYLOAD = payload
    REQUESTS.clear()
    with patch("httpx.AsyncClient", FakeAsyncClient):
        with patch.object(A, "save_booking_to_sheets", return_value=True) as sheet:
            reply, alert, handover = asyncio.run(A.ask_shop_ai(cfg or CFG, user_id, message))
    return reply, alert, handover, sheet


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


# --- T1: normal tool call -> stored draft + code-built summary ----------------
T1_ARGS = {
    "customer_name": "คุณทดสอบ ใจดี",
    "phone": "0812345678",
    "service_name": "ขูดหินปูน",
    "booking_date": FUTURE_ISO,
    "booking_time": "10:30",
}
T1_EXPECTED = dict(T1_ARGS, note="-")


def test_1_tool_call_stores_draft_and_code_reply():
    user = "U-t1"
    key = reset_user(user)
    reply, alert, handover, sheet = run_chat(
        user, "ต้องการจองคิวขูดหินปูนค่ะ", groq_payload("ได้ข้อมูลครบแล้วค่ะ", [tool_call(T1_ARGS)], "tool_calls")
    )

    stored = A.PENDING_BOOKINGS.get(key)
    check("T1: draft stored", stored is not None, stored)
    check("T1: draft all fields", draft_matches(stored, T1_EXPECTED), stored)
    check("T1: customer reply is code-built", reply == expected_propose_reply(T1_EXPECTED), reply)
    check("T1: reply has customer_name", T1_ARGS["customer_name"] in reply, reply)
    check("T1: reply has phone", T1_ARGS["phone"] in reply, reply)
    check("T1: reply has service", T1_ARGS["service_name"] in reply, reply)
    check("T1: reply has thai date", A._thai_date_display(FUTURE_ISO) in reply, reply)
    check("T1: reply has time", T1_ARGS["booking_time"] in reply, reply)
    check("T1: no admin alert", alert is None and handover is None, (alert, handover))

    request = REQUESTS[-1]["json"] if REQUESTS else {}
    check("T1: request sent tools", bool(request.get("tools")), request.get("tools"))
    check("T1: request tool_choice auto", request.get("tool_choice") == "auto", request.get("tool_choice"))


# --- T2: model recap is swapped, tool args are the truth ---------------------
T2_ARGS = {
    "customer_name": "คุณสมหญิง ดีงาม",
    "phone": "0891234567",
    "service_name": "ขูดหินปูน",
    "booking_date": future_iso(21),
    "booking_time": "14:00",
}
T2_EXPECTED = dict(T2_ARGS, note="-")
T2_MODEL_TEXT = (
    "MODEL-TEXT-ONLY\nสรุปการจองค่ะ\n"
    "ชื่อ: คุณสมชาย ใจดี\n"
    "บริการ: ฟอกสีฟัน\n"
    "เบอร์โทร: 081-234-4567\n"
    "วันที่: 1 มกราคม พ.ศ. 2570\n"
    "เวลา: 09:00 น.\n"
    "กรุณาพิมพ์ ยืนยัน"
)


def test_2_model_text_never_reaches_customer():
    user = "U-t2"
    key = reset_user(user)
    reply, alert, handover, sheet = run_chat(
        user, "จองคิวค่ะ", groq_payload(T2_MODEL_TEXT, [tool_call(T2_ARGS)], "tool_calls")
    )

    stored = A.PENDING_BOOKINGS.get(key)
    check("T2: draft from tool args", draft_matches(stored, T2_EXPECTED), stored)
    check("T2: reply equals code-built text", reply == expected_propose_reply(T2_EXPECTED), reply)
    check("T2: no model text marker", "MODEL-TEXT-ONLY" not in reply, reply)
    check("T2: swapped name absent", "คุณสมชาย" not in reply, reply)
    check("T2: swapped service absent", "ฟอกสีฟัน" not in reply, reply)
    check("T2: swapped phone absent", "081-234-4567" not in reply, reply)
    check("T2: tool name present", T2_ARGS["customer_name"] in reply, reply)
    check("T2: tool service present", T2_ARGS["service_name"] in reply, reply)
    check("T2: tool phone present", T2_ARGS["phone"] in reply, reply)


# --- T3: past date -> no draft, bad field วันที่, old draft cleared ----------
def test_3_past_date_rejected_and_old_draft_cleared():
    user = "U-t3"
    key = reset_user(user)
    A.PENDING_BOOKINGS[key] = dict(T1_EXPECTED)
    past_args = dict(T1_ARGS, booking_date=PAST_ISO)

    reply, alert, handover, sheet = run_chat(
        user, "จองคิวค่ะ", groq_payload("รับทราบค่ะ", [tool_call(past_args)], "tool_calls")
    )

    check("T3: old draft cleared", key not in A.PENDING_BOOKINGS, A.PENDING_BOOKINGS.get(key))
    check("T3: date field rejected", reply == msg("_MSG_PROPOSE_BAD_FIELD") % {"field": "วันที่"}, reply)
    check("T3: no success summary", msg("_MSG_PROPOSE_INTRO") not in reply, reply)


# --- T4: bad phone -> no draft ----------------------------------------------
def test_4_bad_phone_rejected():
    user = "U-t4"
    key = reset_user(user)
    bad_args = dict(T1_ARGS, phone="123")

    reply, alert, handover, sheet = run_chat(
        user, "จองคิวค่ะ", groq_payload("รับทราบค่ะ", [tool_call(bad_args)], "tool_calls")
    )

    check("T4: no draft stored", key not in A.PENDING_BOOKINGS, A.PENDING_BOOKINGS.get(key))
    check("T4: phone field rejected", reply == msg("_MSG_PROPOSE_BAD_FIELD") % {"field": "เบอร์โทร"}, reply)


# --- T5: U+2011 dashes in phone -> stored as plain digits -------------------
def test_5_non_breaking_hyphen_phone_normalised():
    user = "U-t5"
    key = reset_user(user)
    args = dict(T1_ARGS, phone="081\u2011234\u20114567", booking_time="11:00")

    reply, alert, handover, sheet = run_chat(
        user, "จองคิวค่ะ", groq_payload("รับทราบค่ะ", [tool_call(args)], "tool_calls")
    )

    stored = A.PENDING_BOOKINGS.get(key) or {}
    check("T5: draft stored", key in A.PENDING_BOOKINGS, A.PENDING_BOOKINGS.get(key))
    check("T5: phone digits only", stored.get("phone") == "0812344567", stored.get("phone"))
    check("T5: reply has plain phone", "0812344567" in reply, reply)


# --- T6: broken JSON arguments -> no crash, no draft -----------------------
def test_6_broken_json_arguments():
    user = "U-t6"
    key = reset_user(user)
    broken = '{"customer_name": "คุณทดสอบ", "phone": "0812345678"'
    content = "ขออภัยค่ะ ระบบยังไม่พร้อม"

    reply, alert, handover, sheet = run_chat(
        user, "จองคิวค่ะ", groq_payload(content, [tool_call(broken)], "tool_calls")
    )

    check("T6: no crash and no draft", key not in A.PENDING_BOOKINGS, A.PENDING_BOOKINGS.get(key))
    check("T6: plain model text returned", reply == content, reply)


# --- T7: summary + ยืนยัน but no draft -> retry message ---------------------
T7_MODEL_TEXT = (
    "สรุปการจองค่ะ\n"
    "ชื่อ: คุณสมชาย ใจดี\n"
    "เบอร์โทร: 081-234-5678\n"
    "บริการ: ขูดหินปูน\n"
    "วันที่: 20 ธันวาคม พ.ศ. 2569\n"
    "เวลา: 10:00 น.\n"
    "กรุณาพิมพ์ ยืนยัน"
)


def test_7_confirm_dead_end_gets_retry():
    user = "U-t7"
    key = reset_user(user)

    reply, alert, handover, sheet = run_chat(user, "จองคิวค่ะ", groq_payload(T7_MODEL_TEXT))

    check("T7: retry message", reply == msg("_MSG_PROPOSE_RETRY"), reply)
    check("T7: no draft stored", key not in A.PENDING_BOOKINGS, A.PENDING_BOOKINGS.get(key))
    check("T7: model summary not sent", "081-234-5678" not in reply, reply)


# --- T8: normal clinic phone without ยืนยัน -> untouched --------------------
T8_MODEL_TEXT = "คลินิกเปิดทำการทุกวันค่ะ สอบถามเพิ่มเติมได้ที่ 053-019-482 นะคะ"


def test_8_clinic_phone_not_replaced():
    user = "U-t8"
    reset_user(user)

    reply, alert, handover, sheet = run_chat(user, "เปิดกี่โมงคะ", groq_payload(T8_MODEL_TEXT))

    check("T8: normal reply untouched", reply == T8_MODEL_TEXT, reply)
    check("T8: clinic phone kept", "053-019-482" in reply, reply)


# --- T9: Gemini tag fallback uses the same code-built reply ----------------
T9_DRAFT = {
    "customer_name": "คุณทดสอบ สอง",
    "phone": "0812349999",
    "service_name": "อุดฟัน",
    "booking_date": future_iso(22),
    "booking_time": "15:15",
    "note": "-",
}
T9_MODEL_TEXT = "รายละเอียดการจองค่ะ\n[BOOKING_DRAFT:" + json.dumps(T9_DRAFT, ensure_ascii=False) + "]"


def test_9_tag_fallback_code_reply():
    user = "U-t9"
    key = reset_user(user)
    reply, alert, handover, sheet = run_chat(user, "จองคิวค่ะ", groq_payload(T9_MODEL_TEXT))

    stored = A.PENDING_BOOKINGS.get(key)
    check("T9: tag draft stored", draft_matches(stored, T9_DRAFT), stored)
    check("T9: tag draft code reply", reply == expected_propose_reply(T9_DRAFT), reply)
    check("T9: tag raw text not used", reply != "รายละเอียดการจองค่ะ", reply)


# --- T10: AI_BOOKING_TOOL switches tools on/off ----------------------------
def test_10_ai_booking_tool_env():
    global NEXT_PAYLOAD
    NEXT_PAYLOAD = {"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}]}
    reqs = {}
    errors = []

    def direct_call():
        REQUESTS.clear()
        with patch("httpx.AsyncClient", FakeAsyncClient):
            try:
                asyncio.run(A._call_groq("test-key", "sys", [], "hi", SHOP, enable_booking_tool=True))
            except Exception as exc:  # TypeError before the feature exists
                errors.append(exc)
        return REQUESTS[-1]["json"] if REQUESTS else None

    try:
        os.environ["AI_BOOKING_TOOL"] = "0"
        reqs["off"] = direct_call()
        os.environ.pop("AI_BOOKING_TOOL", None)
        reqs["default"] = direct_call()
        os.environ["AI_BOOKING_TOOL"] = "1"
        reqs["on"] = direct_call()
    finally:
        os.environ.pop("AI_BOOKING_TOOL", None)

    off = reqs.get("off") or {}
    on = reqs.get("on") or {}
    default = reqs.get("default") or {}
    on_tools = on.get("tools") or []
    function = (on_tools[0] or {}).get("function", {}) if on_tools else {}
    params = function.get("parameters") or {}
    props = params.get("properties") or {}

    check("T10: no tool call errors", not errors, errors)
    check("T10: AI_BOOKING_TOOL=0 sends no tools", "tools" not in off and "tool_choice" not in off, off)
    check("T10: unset sends tools", bool(default.get("tools")), default.get("tools"))
    check("T10: unset tool_choice auto", default.get("tool_choice") == "auto", default.get("tool_choice"))
    check("T10: =1 sends tools", bool(on.get("tools")), on.get("tools"))
    check("T10: tool name", function.get("name") == "propose_booking", function.get("name"))
    check(
        "T10: all 6 params are strings",
        set(props) == {"customer_name", "phone", "service_name", "booking_date", "booking_time", "note"}
        and all(spec.get("type") == "string" for spec in props.values()),
        props,
    )
    check(
        "T10: only note optional",
        set(params.get("required") or []) == {"customer_name", "phone", "service_name", "booking_date", "booking_time"},
        params.get("required"),
    )


# --- T11: end to end: tool call -> ยืนยัน -> claim_booking gets tool args ----
CLAIM_CALLS = []
REAL_CLAIM = db.claim_booking


def tracking_claim(shop_id, user_id, booking):
    CLAIM_CALLS.append(dict(booking))
    return REAL_CLAIM(shop_id, user_id, booking)


def test_11_end_to_end_claim():
    user = "U-t11"
    key = reset_user(user)
    args = {
        "customer_name": "คุณสมหญิง ใจดี",
        "phone": "0891234567",
        "service_name": "ขูดหินปูน",
        "booking_date": future_iso(23),
        "booking_time": "10:30",
        "note": "โทรมาก่อนนะคะ",
    }
    CLAIM_CALLS.clear()
    os.environ["BOOKING_SINK"] = "db"
    try:
        with patch.object(db, "claim_booking", side_effect=tracking_claim):
            reply1, _, _, _ = run_chat(
                user, "ต้องการจองคิวค่ะ", groq_payload("รับทราบค่ะ", [tool_call(args)], "tool_calls")
            )
            check("T11: draft stored before confirm", key in A.PENDING_BOOKINGS, A.PENDING_BOOKINGS.get(key))
            reply2, alert2, handover2, sheet = run_chat(user, "ยืนยัน", groq_payload("ไม่ถูกเรียก"))
    finally:
        os.environ.pop("BOOKING_SINK", None)

    claimed = CLAIM_CALLS[-1] if CLAIM_CALLS else {}
    check("T11: claim_booking called once", len(CLAIM_CALLS) == 1, CLAIM_CALLS)
    for field in ("customer_name", "phone", "service_name", "booking_date", "booking_time", "note"):
        check("T11: claim %s" % field, claimed.get(field) == args[field], claimed.get(field))
    check("T11: draft cleared after confirm", key not in A.PENDING_BOOKINGS, A.PENDING_BOOKINGS.get(key))
    check("T11: success reply", reply2 == A._MSG_OK_CUSTOMER % {"shop": CFG["shop_name"], "summary": A._booking_summary(args)}, reply2)


test_1_tool_call_stores_draft_and_code_reply()
test_2_model_text_never_reaches_customer()
test_3_past_date_rejected_and_old_draft_cleared()
test_4_bad_phone_rejected()
test_5_non_breaking_hyphen_phone_normalised()
test_6_broken_json_arguments()
test_7_confirm_dead_end_gets_retry()
test_8_clinic_phone_not_replaced()
test_9_tag_fallback_code_reply()
test_10_ai_booking_tool_env()
test_11_end_to_end_claim()

for suffix in ("", "-wal", "-shm"):
    try:
        os.unlink(path + suffix)
    except OSError:
        pass

failed = RESULTS.count(False)
print("")
print("TOTAL: %d checks, %d failed" % (len(RESULTS), failed))
raise SystemExit(1 if failed else 0)
