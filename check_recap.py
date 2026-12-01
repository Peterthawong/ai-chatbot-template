import os
import tempfile

_tmp = tempfile.mkdtemp(prefix="recap_")
os.environ["BOOKING_DB_PATH"] = os.path.join(_tmp, "check.db")

import ai_agent as A

FAILS = []
MODEL = "\u0e40\u0e1a\u0e2d\u0e23\u0e4c\u0e42\u0e17\u0e23: 089\u2011999\u20119999\n\u0e1a\u0e23\u0e34\u0e01\u0e32\u0e23: \u0e02\u0e39\u0e14\u0e2b\u0e34\u0e19\u0e1b\u0e39\u0e19\u0e41\u0e25\u0e30\u0e02\u0e31\u0e14\u0e1f\u0e31\u0e19\n\u0e27\u0e31\u0e19\u0e17\u0e35\u0e48: 1 \u0e18\u0e31\u0e19\u0e27\u0e32\u0e04\u0e21 \u0e1e.\u0e28. 2569 (\u0e27\u0e31\u0e19\u0e1e\u0e24\u0e2b\u0e31\u0e2a\u0e1a\u0e14\u0e35)\n\u0e40\u0e27\u0e25\u0e32: 15:30"
CUST = "\u0e0a\u0e37\u0e48\u0e2d \u0e2a\u0e21\u0e43\u0e23 \u0e43\u0e08\u0e2a\u0e21 0899999999 \u0e1e\u0e23\u0e38\u0e48\u0e07\u0e19\u0e35\u0e49 15.30"
NAME = "\u0e2a\u0e21\u0e43\u0e23 \u0e43\u0e08\u0e2a\u0e21"
SERVICE = "\u0e02\u0e39\u0e14\u0e2b\u0e34\u0e19\u0e1b\u0e39\u0e19\u0e41\u0e25\u0e30\u0e02\u0e31\u0e14\u0e1f\u0e31\u0e19"
NO_DATE = "\u0e40\u0e1a\u0e2d\u0e23\u0e4c\u0e42\u0e17\u0e23: 0899999999\n\u0e40\u0e27\u0e25\u0e32: 15:30"
HELLO = "\u0e2a\u0e27\u0e31\u0e2a\u0e14\u0e35\u0e04\u0e48\u0e30"


def check(name, cond, got=""):
    if cond:
        print("ok   -", name)
    else:
        print("FAIL -", name, "->", repr(got))
        FAILS.append(name)


check("baseline: พ.ศ. breaks old parser", A._parse_booking_date("1 \u0e18\u0e31\u0e19\u0e27\u0e32\u0e04\u0e21 \u0e1e.\u0e28. 2569") is None)
check("phone from recap", A._recap_phone(MODEL) == "0899999999", A._recap_phone(MODEL))
check("date from recap", A._recap_date(MODEL) is not None and A._recap_date(MODEL).isoformat() == "2026-12-01", A._recap_date(MODEL))
check("time from recap", A._recap_time(MODEL) == "15:30", A._recap_time(MODEL))
check("service from recap", A._recap_service(MODEL) == SERVICE, A._recap_service(MODEL))
check("name from customer", A._recap_name(CUST, MODEL) == NAME, A._recap_name(CUST, MODEL))

draft = A._draft_from_recap(MODEL, CUST)
check("draft built", draft is not None)
if draft:
    check("draft name", draft["customer_name"] == NAME, draft.get("customer_name"))
    check("draft phone", draft["phone"] == "0899999999", draft.get("phone"))
    check("draft date iso", draft["booking_date"] == "2026-12-01", draft.get("booking_date"))
    check("draft time", draft["booking_time"] == "15:30", draft.get("booking_time"))
    check("draft service", draft["service_name"] == SERVICE, draft.get("service_name"))

check("missing date -> no draft", A._draft_from_recap(NO_DATE, CUST) is None)
check("chit-chat -> no draft", A._draft_from_recap(HELLO, HELLO) is None)

KEY = ("recapshop", "U-recap")
A.PENDING_BOOKINGS.pop(KEY, None)
A.CHAT_HISTORIES[KEY] = [{"role": "user", "text": CUST}, {"role": "model", "text": MODEL}]
check("ensure_draft recovers", A._ensure_draft(KEY) is True)
check("ensure_draft stored", (A.PENDING_BOOKINGS.get(KEY) or {}).get("booking_date") == "2026-12-01", A.PENDING_BOOKINGS.get(KEY))

print("")
print("FAILED:", len(FAILS))
raise SystemExit(1 if FAILS else 0)