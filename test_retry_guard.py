"""Retry guard must look at phone-like tokens, not concatenated digits.

R1: a model message that lists 5 required fields (item numbers 1-5, example
    date "10 ธันวาคม พ.ศ. 2569", example time "14:30", the words "ยืนยัน",
    "วันที่", "เวลา") has no real phone -> the customer must get that message.
R2: the same shape with a real phone ("081-234-4567", hyphen or U+2011) ->
    customer gets _MSG_PROPOSE_RETRY.
R3: a clinic phone ("053-019-482") without "ยืนยัน" -> message not replaced.
R4: a successful propose_booking tool call logs one line and that line carries
    no customer name, phone or user id.

Run: .venv\\Scripts\\python.exe test_retry_guard.py
"""

import asyncio
import json
import logging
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


class ListHandler(logging.Handler):
    def __init__(self):
        super().__init__()
        self.messages = []

    def emit(self, record):
        self.messages.append(record.getMessage())


def check(label, ok, detail=""):
    ok = bool(ok)
    RESULTS.append(ok)
    line = ("PASS  " if ok else "FAIL  ") + label
    if not ok:
        line += "   <- " + repr(detail)[:70]
    print(line.encode("ascii", "backslashreplace").decode("ascii"))


def msg(name):
    return getattr(A, name, "<missing %s>" % name)


def set_payload(payload):
    global NEXT_PAYLOAD
    NEXT_PAYLOAD = payload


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


SHOP = "retryguardshop"
CFG = {
    "shop_id": SHOP,
    "shop_name": "RetryGuardShop",
    "apps_script_url": "https://example.invalid/exec",
    "enable_booking": True,
    "groq_api_key": "test-groq-key",
}
TODAY = datetime.now(A.THAI_TZ).date()
FUTURE_ISO = (TODAY + timedelta(days=20)).isoformat()


def reset_user(user_id):
    key = (SHOP, user_id)
    A.PENDING_BOOKINGS.pop(key, None)
    A.SLOT_BLOCKED.pop(key, None)
    return key


def ask(user_id, user_message, model_text, tool_calls=None, handler=None):
    set_payload(groq_payload(model_text, tool_calls))
    if handler is not None:
        A.logger.addHandler(handler)
        old_level = A.logger.level
        A.logger.setLevel(logging.DEBUG)
    try:
        with patch("httpx.AsyncClient", FakeAsyncClient):
            return asyncio.run(A.ask_shop_ai(CFG, user_id, user_message))
    finally:
        if handler is not None:
            A.logger.removeHandler(handler)
            A.logger.setLevel(old_level)


# --- R1: 5-field checklist with no real phone -------------------------------
R1_TEXT = (
    "กรุณาส่งข้อมูลการจอง 5 ข้อนี้ค่ะ\n"
    "1. ชื่อ-นามสกุล\n"
    "2. เบอร์โทร\n"
    "3. บริการที่ต้องการ\n"
    "4. วันที่ เช่น 10 ธันวาคม พ.ศ. 2569\n"
    "5. เวลา เช่น 14:30\n"
    "แล้วพิมพ์คำว่า ยืนยัน เพื่อยืนยันการจองค่ะ"
)
R1_USER = "U-r1"
reset_user(R1_USER)
reply1, alert1, handover1 = ask(R1_USER, "ต้องเตรียมข้อมูลอะไรบ้างคะ", R1_TEXT)
check("R1: not the retry message", reply1 != msg("_MSG_PROPOSE_RETRY"), reply1)
check("R1: model message delivered", reply1 == R1_TEXT, reply1[:80])
check("R1: no draft stored", (SHOP, R1_USER) not in A.PENDING_BOOKINGS, A.PENDING_BOOKINGS.get((SHOP, R1_USER)))

# --- R2: real phone + confirm + time ---------------------------------------
R2_BASE = (
    "สรุปการจองค่ะ\n"
    "เบอร์โทร: %s\n"
    "วันที่: 20 ธันวาคม พ.ศ. 2569\n"
    "เวลา: 14:30\n"
    "กรุณาพิมพ์ ยืนยัน เพื่อยืนยันการจองค่ะ"
)
for idx, phone in enumerate(("081-234-4567", "081\u2011234\u20114567"), 1):
    user = "U-r2-%d" % idx
    reset_user(user)
    reply2, _, _ = ask(user, "ขอสรุปการจองค่ะ", R2_BASE % phone)
    check("R2: phone %r -> retry" % phone, reply2 == msg("_MSG_PROPOSE_RETRY"), reply2)

# --- R3: clinic phone without confirm --------------------------------------
R3_TEXT = "คลินิกเปิดวันจันทร์ถึงเสาร์ค่ะ สอบถามโทร 053-019-482 ได้เลยค่ะ"
R3_USER = "U-r3"
reset_user(R3_USER)
reply3, _, _ = ask(R3_USER, "ร้านเปิดกี่โมงคะ", R3_TEXT)
check("R3: clinic phone not replaced", reply3 != msg("_MSG_PROPOSE_RETRY"), reply3)
check("R3: message delivered", reply3 == R3_TEXT, reply3[:80])

# --- R4: tool call log is one line without customer data -------------------
R4_NAME = "คุณลูกค้าทดสอบ"
R4_PHONE = "0891234567"
R4_USER = "U-r4"
R4_ARGS = {
    "customer_name": R4_NAME,
    "phone": R4_PHONE,
    "service_name": "ขูดหินปูน",
    "booking_date": FUTURE_ISO,
    "booking_time": "13:45",
}
reset_user(R4_USER)
handler = ListHandler()
reply4, _, _ = ask(
    R4_USER,
    "จองคิวค่ะ",
    "รับทราบค่ะ",
    tool_calls=[tool_call(R4_ARGS)],
    handler=handler,
)
marker = [line for line in handler.messages if "propose_booking tool call received" in line]
check("R4: tool call stored a draft", (SHOP, R4_USER) in A.PENDING_BOOKINGS, list(A.PENDING_BOOKINGS))
check("R4: marker logged once", len(marker) == 1, marker)
check("R4: marker names the shop", bool(marker) and SHOP in marker[0], marker)
check("R4: marker has no customer name", all(R4_NAME not in line for line in marker), marker)
check("R4: marker has no phone", all(R4_PHONE not in line for line in marker), marker)
check("R4: marker has no user id", all(R4_USER not in line for line in marker), marker)

for suffix in ("", "-wal", "-shm"):
    try:
        os.unlink(path + suffix)
    except OSError:
        pass

failed = RESULTS.count(False)
print("")
print("TOTAL: %d checks, %d failed" % (len(RESULTS), failed))
raise SystemExit(1 if failed else 0)
