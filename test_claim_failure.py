import asyncio
import os
import tempfile
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

fd, path = tempfile.mkstemp(suffix=".db")
os.close(fd)
os.environ["BOOKING_DB_PATH"] = path
os.environ.pop("BOOKING_SINK", None)
os.environ["SHADOW_COMMITS"] = "0"

import db
import ai_agent as A

db.init_db()

RESULTS = []


def safe(value, limit=70):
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


# --- Part A: claim_booking raises ------------------------------------------
SHOP = "claimshop"
USER = "U-claim"
CFG = {
    "shop_id": SHOP,
    "shop_name": "ClaimShop",
    "apps_script_url": "https://example.invalid/exec",
}
KEY = (SHOP, USER)

DRAFT = {
    "customer_name": "Somchai Test",
    "phone": "0800000000",
    "service_name": "Facial",
    "booking_date": (datetime.now(A.THAI_TZ).date() + timedelta(days=10)).isoformat(),
    "booking_time": "14:00",
    "note": "-",
}

OK_PHRASE = "\u0e1a\u0e31\u0e19\u0e17\u0e36\u0e01\u0e01\u0e32\u0e23\u0e08\u0e2d\u0e07\u0e04\u0e34\u0e27\u0e40\u0e23\u0e35\u0e22\u0e1a\u0e23\u0e49\u0e2d\u0e22"


def claim_boom(*args, **kwargs):
    claim_boom.calls += 1
    raise RuntimeError("database is locked")


def test_claim_exception():
    A.PENDING_BOOKINGS[KEY] = dict(DRAFT)
    claim_boom.calls = 0
    with patch.object(db, "claim_booking", side_effect=claim_boom):
        with patch.object(A, "save_booking_to_sheets", return_value=True) as sheet:
            reply, alert = asyncio.run(A._commit_booking(CFG, KEY, USER))

    summary = A._booking_summary(DRAFT)
    expected_alert = A._MSG_FAIL_ADMIN_DB % {"shop": "ClaimShop", "summary": summary}

    check("claim raises: claim_booking was called", claim_boom.calls == 1, claim_boom.calls)
    check("claim raises: save_booking_to_sheets not called", sheet.call_count == 0, sheet.call_count)
    check("claim raises: customer gets fail message", reply == A._MSG_FAIL_CUSTOMER, reply)
    check("claim raises: no success phrase", OK_PHRASE not in reply, reply)
    check("claim raises: admin alert present", alert is not None, alert)
    check("claim raises: admin alert uses DB template", alert == expected_alert, alert)
    check("claim raises: draft cleared", KEY not in A.PENDING_BOOKINGS, list(A.PENDING_BOOKINGS.keys()))


# --- Part B: cancel_booking "today" must be the Thai date -------------------
THAI_TZ = timezone(timedelta(hours=7))
FIXED_THAI = datetime(2026, 12, 4, 1, 0, tzinfo=THAI_TZ)  # 18:00 UTC on 2026-12-03
THAI_TODAY = "2026-12-04"
UTC_TODAY = "2026-12-03"


class FixedDatetime(datetime):
    @classmethod
    def now(cls, tz=None):
        if tz is None:
            return FIXED_THAI.replace(tzinfo=None)
        return FIXED_THAI.astimezone(tz)


def seed(shop, user, date, time_text):
    booking = {
        "customer_name": "Cancel Test",
        "phone": "0899999999",
        "service_name": "Cleaning",
        "booking_date": date,
        "booking_time": time_text,
        "note": "-",
    }
    uid, state = db.claim_booking(shop, user, booking)
    return uid, state


def cancel_with_default_clock(shop, user):
    with patch.object(db, "datetime", FixedDatetime):
        return db.cancel_booking(shop, user)


def cancel_with_explicit_today(shop, user, today):
    with patch.object(db, "datetime", FixedDatetime):
        return db.cancel_booking(shop, user, today)


def test_cancel_default_is_thai_today():
    check(
        "clock: 01:00 Thai is still the previous day in UTC",
        FIXED_THAI.date().isoformat() == THAI_TODAY
        and FIXED_THAI.astimezone(timezone.utc).date().isoformat() == UTC_TODAY,
        "%s / %s" % (FIXED_THAI.date().isoformat(), FIXED_THAI.astimezone(timezone.utc).date().isoformat()),
    )

    # Two bookings: one is yesterday in Thai (today in UTC), one is Thai today.
    uid_yesterday, st1 = seed("tzshop", "U-tz-two", UTC_TODAY, "09:00")
    uid_today, st2 = seed("tzshop", "U-tz-two", THAI_TODAY, "10:00")
    check("tz seed: both rows created", st1 == "new" and st2 == "new", (st1, st2))

    row = cancel_with_default_clock("tzshop", "U-tz-two")
    check("tz default: cancels Thai-today booking", row is not None and row["booking_date"] == THAI_TODAY, row and row["booking_date"])
    check(
        "tz default: does not cancel the UTC-today (Thai-yesterday) booking",
        db.get_booking(uid_yesterday)["status"] == "pending_sync",
        db.get_booking(uid_yesterday)["status"],
    )
    check("tz default: returned row marked cancelled", row is not None and row["status"] == "cancelled", row and row["status"])

    # Only a booking on the UTC date exists: after midnight in Thai it is past,
    # so the default (Thai today) must not cancel anything.
    uid_past, st3 = seed("tzshop", "U-tz-past", UTC_TODAY, "11:00")
    check("tz seed: past-only row created", st3 == "new", st3)
    none_row = cancel_with_default_clock("tzshop", "U-tz-past")
    check("tz default: past booking not cancelled", none_row is None, none_row)
    check(
        "tz default: past booking row untouched",
        db.get_booking(uid_past)["status"] == "pending_sync",
        db.get_booking(uid_past)["status"],
    )


def test_cancel_explicit_today_unchanged():
    # Caller-supplied today wins over the clock: asking for tomorrow finds nothing.
    uid_a, st_a = seed("tzshop", "U-tz-explicit-future", THAI_TODAY, "13:00")
    check("tz explicit: seed row created", st_a == "new", st_a)
    row_future = cancel_with_explicit_today("tzshop", "U-tz-explicit-future", "2026-12-05")
    check("tz explicit: tomorrow today= finds nothing", row_future is None, row_future)
    check(
        "tz explicit: row stays pending for tomorrow query",
        db.get_booking(uid_a)["status"] == "pending_sync",
        db.get_booking(uid_a)["status"],
    )

    # Caller-supplied today also works for a date that the Thai clock is past.
    uid_b, st_b = seed("tzshop", "U-tz-explicit-past", UTC_TODAY, "14:00")
    check("tz explicit: second seed row created", st_b == "new", st_b)
    row_past = cancel_with_explicit_today("tzshop", "U-tz-explicit-past", UTC_TODAY)
    check(
        "tz explicit: caller date still cancels that day",
        row_past is not None and row_past["booking_date"] == UTC_TODAY,
        row_past and row_past["booking_date"],
    )


test_claim_exception()
test_cancel_default_is_thai_today()
test_cancel_explicit_today_unchanged()

os.unlink(path)

failed = RESULTS.count(False)
print("")
print("TOTAL: %d checks, %d failed" % (len(RESULTS), failed))
raise SystemExit(1 if failed else 0)
