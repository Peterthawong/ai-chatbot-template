import asyncio
import os
import time
from datetime import datetime, timedelta
from unittest.mock import patch

import ai_agent as A
import tempfile

import db

os.environ.pop("BOOKING_SINK", None)


class FakeDB:
    """In-memory stand-in for db module used by ai_agent."""

    def __init__(self):
        self.rows = {}
        self.claims = []
        self.synced = []
        self.failed = []
        self.raise_on_claim = None
        self.taken_slots = set()

    def claim_booking(self, shop_id, user_id, booking):
        if self.raise_on_claim:
            raise self.raise_on_claim
        uid = db.make_booking_uid(shop_id, user_id, booking)
        self.claims.append((uid, shop_id, user_id))
        prev = self.rows.get(uid)
        if prev is None:
            slot = (shop_id.lower(), booking.get("booking_date"), booking.get("booking_time"))
            if self.taken_slots and slot in self.taken_slots:
                return uid, "slot_taken"
            self.rows[uid] = "pending_sync"
            return uid, "new"
        if prev == "synced":
            return uid, "duplicate_synced"
        return uid, "retry"

    def mark_synced(self, uid):
        self.rows[uid] = "synced"
        self.synced.append(uid)

    def mark_failed(self, uid, error):
        self.rows[uid] = "pending_sync"
        self.failed.append((uid, error))


FAKE = FakeDB()



CONFIG = {
    "shop_id": "testshop",
    "shop_name": "TestShop",
    "apps_script_url": "https://example.invalid/exec",
}

TODAY = datetime.now(A.THAI_TZ).date()
FUTURE = TODAY + timedelta(days=30)
PAST = TODAY - timedelta(days=400)

DRAFT = {
    "customer_name": "Ann",
    "phone": "0812345678",
    "service_name": "Facial",
    "booking_date": FUTURE.isoformat(),
    "booking_time": "14:00",
    "note": "-",
}

KEY = ("testshop", "U123")
RESULTS = []


def safe(value, limit=60):
    text = repr(value)
    if len(text) > limit:
        text = text[:limit] + "..."
    return text.encode("ascii", "backslashreplace").decode("ascii")


def check(name, cond, extra=""):
    cond = bool(cond)
    RESULTS.append(cond)
    label = ("PASS  " if cond else "FAIL  ") + name
    if not cond:
        label += "   <- " + safe(extra)
    print(label)


def reset():
    A.PENDING_BOOKINGS.clear()
    FAKE.rows.clear()
    FAKE.claims.clear()
    FAKE.synced.clear()
    FAKE.failed.clear()
    FAKE.raise_on_claim = None


def draft_with(**overrides):
    d = dict(DRAFT)
    d.update(overrides)
    return d


def expected_ok_reply(b):
    return A._MSG_OK_CUSTOMER % {"shop": "TestShop", "summary": A._booking_summary(b)}


def expected_ok_alert(b):
    return A._MSG_OK_ADMIN % {"shop": "TestShop", "summary": A._booking_summary(b)}


def expected_pending_alert(b, error):
    return (
        A._MSG_PENDING_ADMIN % {"shop": "TestShop", "summary": A._booking_summary(b), "error": error[:120]},
        error[:200],
    )


def run(config=CONFIG, key=KEY, user="U123", fake=None):
    fake = fake or FAKE
    with patch.object(A, "db", fake):
        return asyncio.run(A._commit_booking(config, key, user))


def test_success():
    reset()
    A.PENDING_BOOKINGS[KEY] = dict(DRAFT)
    with patch.object(A, "save_booking_to_sheets", return_value=True) as m:
        reply, alert = run()
    check("success: save called once", m.call_count == 1, m.call_count)
    kw = m.call_args.kwargs
    check("success: shop_id passed", kw.get("shop_id") == "testshop", kw.get("shop_id"))
    check("success: customer_name passed", kw.get("customer_name") == "Ann", kw.get("customer_name"))
    check("success: date normalised to iso", kw.get("booking_date") == FUTURE.isoformat(), kw.get("booking_date"))
    check("success: draft removed", KEY not in A.PENDING_BOOKINGS, list(A.PENDING_BOOKINGS.keys()))
    check("success: ok reply", reply == expected_ok_reply(DRAFT), reply[:30])
    check("success: ok admin alert", alert == expected_ok_alert(DRAFT), (alert or "")[:30])
    check("success: db marked synced", len(FAKE.synced) == 1, FAKE.synced)
    check("success: db not marked failed", len(FAKE.failed) == 0, FAKE.failed)


def test_failure():
    reset()
    A.PENDING_BOOKINGS[KEY] = dict(DRAFT)
    with patch.object(A, "save_booking_to_sheets", return_value=False):
        reply, alert = run()
    check("failure: draft cleared", KEY not in A.PENDING_BOOKINGS, list(A.PENDING_BOOKINGS.keys()))
    check("failure: customer told ok (db saved)", reply == expected_ok_reply(DRAFT), reply[:30])
    check("failure: db marked failed", len(FAKE.failed) == 1, FAKE.failed)
    check("failure: db not synced", len(FAKE.synced) == 0, FAKE.synced)
    check(
        "failure: admin warned pending",
        alert == expected_pending_alert(DRAFT, "Apps Script returned failure"),
        (alert or "")[:40],
    )


def test_timeout():
    reset()
    A.PENDING_BOOKINGS[KEY] = dict(DRAFT)
    old = A.BOOKING_SAVE_TIMEOUT
    A.BOOKING_SAVE_TIMEOUT = 0.2

    def slow(*args, **kwargs):
        time.sleep(0.7)
        return True

    try:
        with patch.object(A, "save_booking_to_sheets", side_effect=slow):
            reply, alert = run()
    finally:
        A.BOOKING_SAVE_TIMEOUT = old
    check("timeout: draft cleared", KEY not in A.PENDING_BOOKINGS, list(A.PENDING_BOOKINGS.keys()))
    check("timeout: customer told ok (db saved)", reply == expected_ok_reply(DRAFT), reply[:30])
    check("timeout: db marked failed", len(FAKE.failed) == 1, FAKE.failed)
    check("timeout: admin warned", alert is not None)


def test_exception():
    reset()
    A.PENDING_BOOKINGS[KEY] = dict(DRAFT)

    def boom(*args, **kwargs):
        raise RuntimeError("sheet exploded")

    with patch.object(A, "save_booking_to_sheets", side_effect=boom):
        reply, alert = run()
    check("exception: draft cleared", KEY not in A.PENDING_BOOKINGS, list(A.PENDING_BOOKINGS.keys()))
    check("exception: customer told ok (db saved)", reply == expected_ok_reply(DRAFT), reply[:30])
    check("exception: db marked failed", len(FAKE.failed) == 1, FAKE.failed)
    check("exception: admin warned", alert is not None)


def test_no_draft():
    reset()
    with patch.object(A, "save_booking_to_sheets", return_value=True) as m:
        reply, alert = run()
    check("no draft: message", reply == A._MSG_NO_DRAFT, reply[:30])
    check("no draft: no alert", alert is None, alert)
    check("no draft: save not called", m.call_count == 0, m.call_count)


def test_past_date_blocked():
    reset()
    bad = draft_with(booking_date=PAST.isoformat())
    A.PENDING_BOOKINGS[KEY] = dict(bad)
    with patch.object(A, "save_booking_to_sheets", return_value=True) as m:
        reply, alert = run()
    check("past date: save not called", m.call_count == 0, m.call_count)
    check("past date: bad-date reply", reply == expected_bad_date(PAST.isoformat(), PAST), reply[:40])
    check("past date: admin warned", alert is not None)
    check("past date: draft kept", KEY in A.PENDING_BOOKINGS, list(A.PENDING_BOOKINGS.keys()))
    check("past date: draft date cleared", A.PENDING_BOOKINGS[KEY].get("booking_date") == "", A.PENDING_BOOKINGS[KEY].get("booking_date"))


def test_unparseable_blocked():
    reset()
    A.PENDING_BOOKINGS[KEY] = draft_with(booking_date="soon")
    with patch.object(A, "save_booking_to_sheets", return_value=True) as m:
        reply, alert = run()
    check("junk date: save not called", m.call_count == 0, m.call_count)
    check("junk date: bad-date reply", reply == expected_bad_date("soon", None, A._MSG_BAD_DATE_UNREADABLE), reply[:40])


def test_far_future_blocked():
    reset()
    far = TODAY + timedelta(days=A.BOOKING_MAX_DAYS_AHEAD + 30)
    A.PENDING_BOOKINGS[KEY] = draft_with(booking_date=far.isoformat())
    with patch.object(A, "save_booking_to_sheets", return_value=True) as m:
        reply, alert = run()
    check("far date: save not called", m.call_count == 0, m.call_count)
    check("far date: bad-date reply", reply == expected_bad_date(far.isoformat(), far, A._MSG_BAD_DATE_FAR), reply[:40])


def test_thai_date_normalised():
    reset()
    month_name = A.THAI_MONTHS[FUTURE.month]
    thai_style = "%d %s %d" % (FUTURE.day, month_name, FUTURE.year + 543)
    A.PENDING_BOOKINGS[KEY] = draft_with(booking_date=thai_style, booking_time="13.00")
    with patch.object(A, "save_booking_to_sheets", return_value=True) as m:
        reply, alert = run()
    kw = m.call_args.kwargs
    check("thai date: converted", kw.get("booking_date") == FUTURE.isoformat(), kw.get("booking_date"))
    check("thai date: time normalised", kw.get("booking_time") == "13:00", kw.get("booking_time"))
    check("thai date: ok reply", reply.startswith(A._MSG_OK_CUSTOMER.split("!")[0]), reply[:30])


def test_guard_disabled():
    reset()
    A.PENDING_BOOKINGS[KEY] = draft_with(booking_date="2023-12-05")
    old = A.BOOKING_DATE_GUARD
    A.BOOKING_DATE_GUARD = False
    try:
        with patch.object(A, "save_booking_to_sheets", return_value=True) as m:
            reply, alert = run()
    finally:
        A.BOOKING_DATE_GUARD = old
    kw = m.call_args.kwargs
    check("guard off: save called", m.call_count == 1, m.call_count)
    check("guard off: old date passed through", kw.get("booking_date") == "2023-12-05", kw.get("booking_date"))


def expected_bad_date(raw_shown, parsed, msg=None):
    shown = A._thai_date_text(parsed) if parsed else raw_shown
    return (msg or A._MSG_BAD_DATE_CUSTOMER) % {"date": shown, "today": A._thai_date_text(TODAY)}


def test_parser():
    d = A._parse_booking_date
    check("parser: iso", d("2026-12-05") is not None and d("2026-12-05").isoformat() == "2026-12-05")
    check("parser: dmy slash be", d("5/12/2569").isoformat() == "2026-12-05", d("5/12/2569"))
    check("parser: iso be", d("2569-12-05").isoformat() == "2026-12-05", d("2569-12-05"))
    check("parser: junk is none", d("soon") is None, d("soon"))
    check("parser: invalid day is none", d("2026-02-31") is None, d("2026-02-31"))
    check("parser: empty is none", d("") is None, d(""))
    t = A._parse_booking_time
    check("parser: time dot", t("13.00") == "13:00", t("13.00"))
    check("parser: time colon", t("9:5") == "09:05", t("9:05"))
    check("parser: time junk", t("soon") is None, t("soon"))



def test_duplicate_booking():
    reset()
    A.PENDING_BOOKINGS[KEY] = dict(DRAFT)
    with patch.object(A, "save_booking_to_sheets", return_value=True):
        run()
    A.PENDING_BOOKINGS[KEY] = dict(DRAFT)
    with patch.object(A, "save_booking_to_sheets", return_value=True) as m:
        reply, alert = run()
    check("duplicate: sheet not called again", m.call_count == 0, m.call_count)
    check("duplicate: duplicate reply", reply == A._MSG_DUPLICATE_CUSTOMER, reply[:30])
    check("duplicate: no admin alert", alert is None, alert)
    check("duplicate: draft cleared", KEY not in A.PENDING_BOOKINGS, list(A.PENDING_BOOKINGS.keys()))


def test_db_unavailable_fallback():
    reset()
    A.PENDING_BOOKINGS[KEY] = dict(DRAFT)
    FAKE.raise_on_claim = RuntimeError("db is down")
    with patch.object(A, "save_booking_to_sheets", return_value=False):
        reply, alert = run()
    check("db down + sheet fail: fail reply", reply == A._MSG_FAIL_CUSTOMER, reply[:30])
    check("db down + sheet fail: fail alert", alert is not None, alert)


def test_db_retry_after_failure():
    reset()
    A.PENDING_BOOKINGS[KEY] = dict(DRAFT)
    with patch.object(A, "save_booking_to_sheets", return_value=False):
        run()
    A.PENDING_BOOKINGS[KEY] = dict(DRAFT)
    with patch.object(A, "save_booking_to_sheets", return_value=True) as m:
        reply, alert = run()
    check("retry: sheet called", m.call_count == 1, m.call_count)
    check("retry: state is retry", FAKE.claims[-1][0] in FAKE.rows, FAKE.claims)
    check("retry: synced after retry", len(FAKE.synced) == 1, FAKE.synced)
    check("retry: pending cleared", len(FAKE.failed) == 1, FAKE.failed)

test_success()
test_failure()
test_timeout()
test_exception()
test_no_draft()
test_past_date_blocked()
test_unparseable_blocked()
test_far_future_blocked()
test_thai_date_normalised()
test_guard_disabled()

def test_bad_date_message_content():
    reset()
    A.PENDING_BOOKINGS[KEY] = draft_with(booking_date=PAST.isoformat())
    with patch.object(A, "save_booking_to_sheets", return_value=True):
        reply, alert = run()
    check("bad-date reply names parsed date", A._thai_date_text(PAST) in reply, reply[:60])
    check("bad-date reply names today", A._thai_date_text(TODAY) in reply, reply[:60])
    check("bad-date reply has no placeholder", "%(" not in reply, reply[:60])

    reset()
    A.PENDING_BOOKINGS[KEY] = draft_with(booking_date="soon")
    with patch.object(A, "save_booking_to_sheets", return_value=True):
        reply2, alert2 = run()
    check("junk reply echoes raw value", "soon" in reply2, reply2[:60])
    check("junk reply has no placeholder", "%(" not in reply2, reply2[:60])


def test_thai_date_text():
    d = A._thai_date_text
    check("thai_text none", d(None) == "-", d(None))
    check("thai_text known", d(TODAY) == "%d %s พ.ศ. %d" % (TODAY.day, A.THAI_MONTHS[TODAY.month], TODAY.year + 543), d(TODAY))




def test_slot_taken_blocks_booking():
    reset()
    FAKE.taken_slots = {("testshop", FUTURE.isoformat(), "10:00")}
    A.PENDING_BOOKINGS[KEY] = draft_with(booking_date=FUTURE.isoformat(), booking_time="10:00")
    with patch.object(A, "save_booking_to_sheets", return_value=True) as m:
        reply, alert = run()
    check("slot taken: sheet not called", m.call_count == 0, m.call_count)
    check("slot taken: customer told", reply.startswith(A._MSG_SLOT_TAKEN_CUSTOMER.split("%")[0].strip()[:12]), reply[:40])
    check("slot taken: admin warned", alert is not None)
    check("slot taken: draft cleared", KEY not in A.PENDING_BOOKINGS)
    check("slot taken: recovery blocked", A._ensure_draft(KEY) is False)
    FAKE.taken_slots = set()
    A.SLOT_BLOCKED.pop(KEY, None)


def test_bad_time_blocks_commit():
    reset()
    A.PENDING_BOOKINGS[KEY] = draft_with(booking_date=FUTURE.isoformat(), booking_time="afternoon")
    with patch.object(A, "save_booking_to_sheets", return_value=True) as m:
        reply, alert = run()
    check("bad time: sheet not called", m.call_count == 0, m.call_count)
    check("bad time: customer told", "afternoon" in reply, reply[:40])
    check("bad time: no admin alert", alert is None)



test_parser()
test_duplicate_booking()
test_db_unavailable_fallback()
test_db_retry_after_failure()
test_bad_date_message_content()
test_thai_date_text()
test_slot_taken_blocks_booking()
test_bad_time_blocks_commit()


def test_sink_db_success():
    reset()
    A.PENDING_BOOKINGS[KEY] = dict(DRAFT)
    os.environ["BOOKING_SINK"] = "db"
    try:
        with patch.object(A, "save_booking_to_sheets", return_value=True) as m:
            reply, alert = run()
    finally:
        os.environ.pop("BOOKING_SINK", None)
    check("sink db: sheet not called", m.call_count == 0, m.call_count)
    check("sink db: ok reply", reply == expected_ok_reply(DRAFT), reply[:30])
    check("sink db: ok admin alert", alert == expected_ok_alert(DRAFT), (alert or "")[:30])
    check("sink db: db marked synced", len(FAKE.synced) == 1, FAKE.synced)
    check("sink db: db not marked failed", len(FAKE.failed) == 0, FAKE.failed)
    check("sink db: draft cleared", KEY not in A.PENDING_BOOKINGS)


def test_sink_db_claim_fails():
    reset()
    A.PENDING_BOOKINGS[KEY] = dict(DRAFT)
    FAKE.raise_on_claim = RuntimeError("db is down")
    os.environ["BOOKING_SINK"] = "db"
    try:
        with patch.object(A, "save_booking_to_sheets", return_value=True) as m:
            reply, alert = run()
    finally:
        os.environ.pop("BOOKING_SINK", None)
        FAKE.raise_on_claim = None
    expected = A._MSG_FAIL_ADMIN_DB % {"shop": "TestShop", "summary": A._booking_summary(DRAFT)}
    check("sink db claim fail: fail reply", reply == A._MSG_FAIL_CUSTOMER, reply[:30])
    check("sink db claim fail: db admin message", alert == expected, (alert or "")[:40])
    check("sink db claim fail: sheet not called", m.call_count == 0, m.call_count)
    check("sink db claim fail: no mark_synced", len(FAKE.synced) == 0, FAKE.synced)
    check("sink db claim fail: no pending row", len(FAKE.failed) == 0, FAKE.failed)


def test_sink_unknown_falls_back_to_sheets():
    reset()
    A.PENDING_BOOKINGS[KEY] = dict(DRAFT)
    os.environ["BOOKING_SINK"] = "banana"
    try:
        with patch.object(A, "save_booking_to_sheets", return_value=True) as m:
            reply, alert = run()
    finally:
        os.environ.pop("BOOKING_SINK", None)
    check("sink banana: sheet called", m.call_count == 1, m.call_count)
    check("sink banana: ok reply", reply == expected_ok_reply(DRAFT), reply[:30])
    check("sink banana: db synced", len(FAKE.synced) == 1, FAKE.synced)


def test_sink_db_fast_path_without_apps_script():
    reset()
    cfg = dict(CONFIG)
    cfg["apps_script_url"] = ""
    cfg["enable_booking"] = True
    A.PENDING_BOOKINGS[KEY] = dict(DRAFT)
    os.environ["BOOKING_SINK"] = "db"
    try:
        with patch.object(A, "db", FAKE):
            with patch.object(A, "_remember_customer", lambda *a, **k: None):
                with patch.object(A, "save_booking_to_sheets", return_value=True) as m:
                    reply, alert, handover = asyncio.run(
                        A.ask_shop_ai(cfg, "U123", "\u0e22\u0e37\u0e19\u0e22\u0e31\u0e19")
                    )
    finally:
        os.environ.pop("BOOKING_SINK", None)
    check("sink db fast-path: sheet not called", m.call_count == 0, m.call_count)
    check("sink db fast-path: ok reply", reply == expected_ok_reply(DRAFT), reply[:30])
    check("sink db fast-path: ok admin alert", alert == expected_ok_alert(DRAFT), (alert or "")[:30])
    check("sink db fast-path: no handover", handover is None, handover)
    check("sink db fast-path: db synced", len(FAKE.synced) == 1, FAKE.synced)


test_sink_db_success()
test_sink_db_claim_fails()
test_sink_unknown_falls_back_to_sheets()
test_sink_db_fast_path_without_apps_script()

print("")
print("TOTAL: %d checks, %d failed" % (len(RESULTS), RESULTS.count(False)))

raise SystemExit(1 if False in RESULTS else 0)
