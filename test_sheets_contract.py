"""Apps Script contract: booking_uid, secret, strict SUCCESS, and callers.

S1: save sends booking_uid only when non-empty and never sends "action".
S2: cancel always sends action=cancel and booking_uid when given.
S3: APPS_SCRIPT_SECRET is read on every call; unset/blank means no field.
S4: only HTTP 2xx + body.strip() == "SUCCESS" counts as success.
S5: the secret value never reaches a log record.
S6: _commit_booking / _cancel_booking forward the uid they already hold.

Run: .venv\\Scripts\\python.exe test_sheets_contract.py
"""

import asyncio
import logging
import os
import tempfile
from datetime import datetime, timedelta
from unittest.mock import patch

fd, path = tempfile.mkstemp(suffix=".db")
os.close(fd)
os.environ["BOOKING_DB_PATH"] = path
os.environ["SHADOW_COMMITS"] = "0"
os.environ.pop("BOOKING_SINK", None)
os.environ.pop("APPS_SCRIPT_SECRET", None)

import db
import ai_agent as A
import sheets_service as S

db.init_db()

RESULTS = []


def check(label, ok, detail=""):
    ok = bool(ok)
    RESULTS.append(ok)
    line = ("PASS  " if ok else "FAIL  ") + label
    if not ok:
        line += "   <- " + repr(detail)[:70]
    print(line.encode("ascii", "backslashreplace").decode("ascii"))


class FakeResponse:
    def __init__(self, status_code=200, text="SUCCESS"):
        self.status_code = status_code
        self.text = text


class FakeClient:
    def __init__(self, post_fn, **kwargs):
        self._post_fn = post_fn

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return False

    def post(self, url, json=None):
        return self._post_fn(url, json=json)


BASE = {
    "apps_script_url": "https://example.invalid/exec",
    "customer_name": "Test Customer",
    "phone": "0812345678",
    "service_name": "Cleaning",
    "booking_date": "2026-12-20",
    "booking_time": "10:00",
    "note": "-",
    "user_id": "U-test",
    "shop_id": "testshop",
    "shop_name": "Test Shop",
}


def call(fn, response_text="SUCCESS", status=200, **overrides):
    """Run one sheets_service call with a fake HTTP client.

    Returns (return_value, payload, [every payload captured]).
    """
    kwargs = dict(BASE)
    kwargs.update(overrides)
    payloads = []

    def post(url, json=None):
        payloads.append(json)
        return FakeResponse(status, response_text)

    try:
        with patch.object(S.httpx, "Client", lambda **options: FakeClient(post)):
            result = fn(**kwargs)
    except TypeError:
        # Pre-fix baseline: the new keyword does not exist yet.
        return False, {}, payloads
    return result, (payloads[0] if payloads else {}), payloads


class ListHandler(logging.Handler):
    def __init__(self):
        super().__init__()
        self.messages = []

    def emit(self, record):
        self.messages.append(record.getMessage())


# --- S1: save sends booking_uid, never "action" ------------------------------
ok, payload, _ = call(S.save_booking_to_sheets, booking_uid="UID-S1-ABC")
check("S1: save returns True", ok is True, ok)
check("S1: booking_uid in payload", payload.get("booking_uid") == "UID-S1-ABC", payload.get("booking_uid"))
check("S1: save payload has no action", "action" not in payload, sorted(payload))

ok, payload, _ = call(S.save_booking_to_sheets)
check("S1: save without uid returns True", ok is True, ok)
check("S1: no booking_uid when not given", "booking_uid" not in payload, sorted(payload))
check("S1: default save payload has no action", "action" not in payload, sorted(payload))

# --- S2: cancel always sends action=cancel ----------------------------------
ok, payload, _ = call(S.cancel_booking_in_sheets, booking_uid="UID-S2-ABC")
check("S2: cancel returns True", ok is True, ok)
check("S2: cancel payload action", payload.get("action") == "cancel", payload.get("action"))
check("S2: cancel booking_uid", payload.get("booking_uid") == "UID-S2-ABC", payload.get("booking_uid"))

ok, payload, _ = call(S.cancel_booking_in_sheets)
check("S2: cancel without uid still action=cancel", payload.get("action") == "cancel", payload.get("action"))
check("S2: cancel without uid has no booking_uid", "booking_uid" not in payload, sorted(payload))

# --- S3: secret is read on every call --------------------------------------
os.environ["APPS_SCRIPT_SECRET"] = "secret-alpha"
ok, payload_save, _ = call(S.save_booking_to_sheets, booking_uid="UID-S3-1")
ok2, payload_cancel, _ = call(S.cancel_booking_in_sheets, booking_uid="UID-S3-1")
check("S3: save sends secret", payload_save.get("secret") == "secret-alpha", payload_save.get("secret"))
check("S3: cancel sends secret", payload_cancel.get("secret") == "secret-alpha", payload_cancel.get("secret"))

os.environ["APPS_SCRIPT_SECRET"] = "secret-beta"
ok, payload_save2, _ = call(S.save_booking_to_sheets)
ok2, payload_cancel2, _ = call(S.cancel_booking_in_sheets)
check("S3: save re-reads secret", payload_save2.get("secret") == "secret-beta", payload_save2.get("secret"))
check("S3: cancel re-reads secret", payload_cancel2.get("secret") == "secret-beta", payload_cancel2.get("secret"))

os.environ.pop("APPS_SCRIPT_SECRET", None)
ok, payload_none, _ = call(S.save_booking_to_sheets)
ok2, payload_none_c, _ = call(S.cancel_booking_in_sheets)
check("S3: unset secret -> no field (save)", "secret" not in payload_none, sorted(payload_none))
check("S3: unset secret -> no field (cancel)", "secret" not in payload_none_c, sorted(payload_none_c))

os.environ["APPS_SCRIPT_SECRET"] = ""
ok, payload_blank, _ = call(S.save_booking_to_sheets)
ok2, payload_blank_c, _ = call(S.cancel_booking_in_sheets)
check("S3: blank secret -> no field (save)", "secret" not in payload_blank, sorted(payload_blank))
check("S3: blank secret -> no field (cancel)", "secret" not in payload_blank_c, sorted(payload_blank_c))
os.environ.pop("APPS_SCRIPT_SECRET", None)

# --- S4: strict success -----------------------------------------------------
for body in ("SUCCESS", " SUCCESS\n"):
    ok_s, _, _ = call(S.save_booking_to_sheets, response_text=body)
    ok_c, _, _ = call(S.cancel_booking_in_sheets, response_text=body)
    check("S4: save accepts %r" % body, ok_s is True, ok_s)
    check("S4: cancel accepts %r" % body, ok_c is True, ok_c)

for body in ("NOT_FOUND", "UNAUTHORIZED", "ERROR", "", "<html>login</html>", "success"):
    ok_s, _, _ = call(S.save_booking_to_sheets, response_text=body)
    ok_c, _, _ = call(S.cancel_booking_in_sheets, response_text=body)
    check("S4: save rejects %r" % body, ok_s is False, ok_s)
    check("S4: cancel rejects %r" % body, ok_c is False, ok_c)

long_body = "Z" * 100
handler = ListHandler()
S.logger.addHandler(handler)
old_level = S.logger.level
S.logger.setLevel(logging.DEBUG)
try:
    ok_s, _, _ = call(S.save_booking_to_sheets, response_text=long_body)
finally:
    S.logger.removeHandler(handler)
    S.logger.setLevel(old_level)
logged = "\n".join(handler.messages)
check("S4: long body rejected", ok_s is False, ok_s)
check("S4: warning shows first 40 chars", "Z" * 40 in logged, logged[:80])
check("S4: warning truncates at 40 chars", "Z" * 41 not in logged, logged[:80])

# --- S5: secret never logged ------------------------------------------------
SENTINEL = "SECRET-SENTINEL-9f2c7a"
os.environ["APPS_SCRIPT_SECRET"] = SENTINEL
handler = ListHandler()
S.logger.addHandler(handler)
old_level = S.logger.level
S.logger.setLevel(logging.DEBUG)
try:
    ok_s, payload_s, _ = call(S.save_booking_to_sheets, response_text="UNAUTHORIZED", booking_uid="UID-S5")
    ok_c, payload_c, _ = call(S.cancel_booking_in_sheets, response_text="UNAUTHORIZED", booking_uid="UID-S5")
finally:
    S.logger.removeHandler(handler)
    S.logger.setLevel(old_level)
    os.environ.pop("APPS_SCRIPT_SECRET", None)
logged = "\n".join(handler.messages)
check("S5: control - secret is sent", payload_s.get("secret") == SENTINEL and payload_c.get("secret") == SENTINEL)
check("S5: secret absent from logs", SENTINEL not in logged, logged[:120])
check("S5: customer name absent from logs", BASE["customer_name"] not in logged, logged[:120])

# --- S6: callers forward the uid they already hold --------------------------
SHOP = "sheetscontractshop"
CFG = {
    "shop_id": SHOP,
    "shop_name": "SheetsContractShop",
    "apps_script_url": "https://example.invalid/exec",
    "enable_booking": True,
}
FUTURE = (datetime.now(A.THAI_TZ).date() + timedelta(days=20)).isoformat()


def draft(name, phone, time_value):
    return {
        "customer_name": name,
        "phone": phone,
        "service_name": "Cleaning",
        "booking_date": FUTURE,
        "booking_time": time_value,
        "note": "-",
    }


CLAIM_UID = "claim-uid-0123456789abcdef"
KEY = (SHOP, "U-s6-commit")
A.PENDING_BOOKINGS[KEY] = draft("Commit Customer", "0811112222", "10:00")
with patch.object(db, "claim_booking", return_value=(CLAIM_UID, "new")), \
        patch.object(db, "mark_synced"), \
        patch.object(A, "save_booking_to_sheets", return_value=True) as sheet:
    asyncio.run(A._commit_booking(CFG, KEY, "U-s6-commit"))
kw = sheet.call_args.kwargs if sheet.call_count else {}
check("S6: commit calls save once", sheet.call_count == 1, sheet.call_count)
check("S6: commit sends claim uid", kw.get("booking_uid") == CLAIM_UID, kw.get("booking_uid"))

CANCEL_UID, cancel_state = db.claim_booking(
    SHOP, "U-s6-cancel", draft("Cancel Customer", "0822223333", "11:00")
)
check("S6: seed cancel row", cancel_state == "new", cancel_state)
with patch.object(A, "cancel_booking_in_sheets", return_value=True) as cancel_sheet:
    asyncio.run(A._cancel_booking(CFG, (SHOP, "U-s6-cancel"), "U-s6-cancel"))
kw = cancel_sheet.call_args.kwargs if cancel_sheet.call_count else {}
check("S6: cancel calls sheet once", cancel_sheet.call_count == 1, cancel_sheet.call_count)
check("S6: cancel sends row uid", kw.get("booking_uid") == CANCEL_UID, kw.get("booking_uid"))

for suffix in ("", "-wal", "-shm"):
    try:
        os.unlink(path + suffix)
    except OSError:
        pass

failed = RESULTS.count(False)
print("")
print("TOTAL: %d checks, %d failed" % (len(RESULTS), failed))
raise SystemExit(1 if failed else 0)
