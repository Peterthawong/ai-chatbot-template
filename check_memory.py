import os
import tempfile
from datetime import datetime, timedelta, timezone

_tmp = tempfile.mkdtemp(prefix="memory_")
os.environ["BOOKING_DB_PATH"] = os.path.join(_tmp, "check.db")

import ai_agent as A
import db

FAILS = []
SHOP = "memshop"
USER = "U-test-1"


def check(name, cond, got=""):
    if cond:
        print("ok   -", name)
    else:
        print("FAIL -", name, "->", repr(got))
        FAILS.append(name)


def stamp(days=0):
    return (datetime.now(timezone.utc) + timedelta(days=days)).isoformat(timespec="seconds")


A.CUSTOMER_PROFILES.pop((SHOP, USER), None)

check("empty: no profile", A._load_profile(SHOP, USER) is None)
check("empty: no note", A._customer_memory_note(SHOP, USER) == "")

A._remember_customer(SHOP, USER)
p = A._load_profile(SHOP, USER)
check("touch: profile created", p is not None)
check("touch: expires ~7d", stamp(6) < p["expires_at"] <= stamp(8), p.get("expires_at"))

future = (datetime.now(timezone.utc) + timedelta(days=40)).date().isoformat()
A._remember_customer(SHOP, USER, {
    "customer_name": "Au",
    "phone": "0899999999",
    "service_name": "x",
    "booking_date": future,
})
p = A._load_profile(SHOP, USER)
check("booking: name kept", p.get("customer_name") == "Au", p.get("customer_name"))
check("booking: expiry to appt", p["expires_at"][:10] == future, p.get("expires_at"))
check("booking: last appt stored", p.get("last_booking_date") == future)

later = (datetime.now(timezone.utc) + timedelta(days=60)).date().isoformat()
A._remember_customer(SHOP, USER, {"booking_date": later})
check("chain: extends again", A._load_profile(SHOP, USER)["expires_at"][:10] == later)

note = A._customer_memory_note(SHOP, USER)
check("note: has name", "Au" in note, note)
check("note: has phone", "0899999999" in note, note)

A.CUSTOMER_PROFILES[(SHOP, USER)] = {"expires_at": stamp(-1), "customer_name": "Old"}
check("expired: hidden", A._load_profile(SHOP, USER) is None)
check("expired: no note", A._customer_memory_note(SHOP, USER) == "")

db.prune_state()
check("prune: expired row removed", (SHOP, USER) not in A.CUSTOMER_PROFILES)

print("")
print("FAILED:", len(FAILS))
raise SystemExit(1 if FAILS else 0)