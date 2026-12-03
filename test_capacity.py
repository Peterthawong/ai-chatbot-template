import importlib
import os
import sqlite3
import tempfile

fd, path = tempfile.mkstemp(suffix=".db")
os.close(fd)
os.environ["BOOKING_DB_PATH"] = path
os.environ.pop("DEFAULT_SERVICE_MINUTES", None)
os.environ.pop("SHOP_CAPACITY", None)

import db

importlib.reload(db)
db.init_db()

bad = 0


def check(label, ok, detail=""):
    global bad
    if not ok:
        bad += 1
    print("%s  %-52s %s" % ("PASS" if ok else "FAIL", label, detail))


def booking(when, service="cleaning", date="2026-12-10", shop="shopx", user="U1"):
    return db.claim_booking(
        shop,
        user,
        {
            "customer_name": "Ann",
            "phone": "0812345678",
            "service_name": service,
            "booking_date": date,
            "booking_time": when,
        },
    )


def add_service(shop, service, minutes):
    conn = sqlite3.connect(path)
    try:
        conn.execute(
            "INSERT INTO services (shop_id, service_name, duration_min) VALUES (?, ?, ?)",
            (shop.lower(), service, minutes),
        )
        conn.commit()
    finally:
        conn.close()


def mark_cancelled(uid):
    conn = sqlite3.connect(path)
    try:
        conn.execute("UPDATE bookings SET status = 'cancelled' WHERE booking_uid = ?", (uid,))
        conn.commit()
    finally:
        conn.close()


# --- same time exactly -------------------------------------------------------
_, st = booking("10:00", shop="exact", user="U1")
check("exact: first booking new", st == "new", st)
_, st = booking("10:00", shop="exact", user="U2")
check("exact same time -> slot_taken", st == "slot_taken", st)

# --- 60-minute default overlaps ---------------------------------------------
_, st = booking("10:00", shop="offset", user="U1")
check("offset: first booking new", st == "new", st)
_, st = booking("10:30", shop="offset", user="U2")
check("10:00 (60 min) then 10:30 -> slot_taken", st == "slot_taken", st)

# --- touching edge is free ---------------------------------------------------
_, st = booking("10:00", shop="edge", user="U1")
_, st = booking("11:00", shop="edge", user="U2")
check("10:00 (60 min) then 11:00 -> new", st == "new", st)

# --- reverse direction -------------------------------------------------------
_, st = booking("10:30", shop="reverse", user="U1")
_, st = booking("10:00", shop="reverse", user="U2")
check("existing 10:30, new 10:00 -> slot_taken", st == "slot_taken", st)

# --- services table drives the duration -------------------------------------
add_service("short", "cleaning", 30)
_, st = booking("10:00", shop="short", user="U1")
check("short: first booking new", st == "new", st)
_, st = booking("10:30", shop="short", user="U2")
check("services 30 min: 10:00 then 10:30 -> new", st == "new", st)

add_service("long", "cleaning", 90)
_, st = booking("10:00", shop="long", user="U1")
_, st = booking("11:00", shop="long", user="U2")
check("services 90 min: 10:00 then 11:00 -> slot_taken", st == "slot_taken", st)

# --- unknown service falls back to the default -------------------------------
_, st = booking("10:00", shop="unknown", user="U1", service="mystery")
_, st = booking("10:30", shop="unknown", user="U2", service="mystery")
check("unknown service -> default 60 -> slot_taken", st == "slot_taken", st)

# --- DEFAULT_SERVICE_MINUTES is read per call, not at import -----------------
os.environ["DEFAULT_SERVICE_MINUTES"] = "30"
_, st = booking("10:00", shop="envshop", user="U1", service="mystery")
check("env 30: first booking new", st == "new", st)
_, st = booking("10:30", shop="envshop", user="U2", service="mystery")
check("env DEFAULT_SERVICE_MINUTES=30: 10:30 -> new", st == "new", st)
os.environ.pop("DEFAULT_SERVICE_MINUTES", None)

_, st = booking("10:00", shop="envback", user="U1", service="mystery")
_, st = booking("10:30", shop="envback", user="U2", service="mystery")
check("env unset again -> 60 -> slot_taken", st == "slot_taken", st)

# --- cancelled rows do not hold the slot -------------------------------------
uid, st = booking("12:00", shop="cancelled", user="U1")
mark_cancelled(uid)
_, st = booking("12:00", shop="cancelled", user="U2")
check("cancelled row does not block", st == "new", st)

# --- tenant and date isolation ----------------------------------------------
_, st = booking("13:00", shop="shopA", user="U1")
_, st = booking("13:00", shop="shopB", user="U1")
check("other shop same slot -> new", st == "new", st)

_, st = booking("14:00", shop="dates", user="U1", date="2026-12-11")
_, st = booking("14:00", shop="dates", user="U1", date="2026-12-12")
check("other date same time -> new", st == "new", st)

# --- junk time is never slot-checked ----------------------------------------
_, st = booking("soon", shop="junk", user="U1")
check("junk time -> new", st == "new", st)

# --- schema guard ------------------------------------------------------------
try:
    add_service("zero", "bad", 0)
    rejected = False
except sqlite3.IntegrityError:
    rejected = True
check("duration_min = 0 rejected by CHECK", rejected)

# --- backward compatibility: 4-arg call still works --------------------------
with db._connect() as conn:
    taken = db._slot_taken(conn, "shopA", "2026-12-10", "13:00")
check("4-arg _slot_taken call still works", taken is True, taken)

# --- SHOP_CAPACITY (phase 2) -------------------------------------------------
os.environ.pop("SHOP_CAPACITY", None)
_, st = booking("10:00", shop="capone", user="U1")
_, st = booking("10:30", shop="capone", user="U2")
check("cap default 1: 10:00 then 10:30 -> slot_taken", st == "slot_taken", st)

os.environ["SHOP_CAPACITY"] = "2"
_, st = booking("10:00", shop="captwo", user="U1")
_, st = booking("10:30", shop="captwo", user="U2")
check("cap 2: 10:00 then 10:30 -> new", st == "new", st)
_, st = booking("10:15", shop="captwo", user="U3")
check("cap 2: 10:15 overlaps 2 rows -> slot_taken", st == "slot_taken", st)

os.environ["SHOP_CAPACITY"] = "3"
_, st = booking("10:00", shop="capthree", user="U1")
_, st = booking("10:30", shop="capthree", user="U2")
_, st = booking("10:15", shop="capthree", user="U3")
check("cap 3: 10:15 overlaps 2 rows -> new", st == "new", st)

os.environ["SHOP_CAPACITY"] = "2"
_, st = booking("10:00", shop="capedge", user="U1")
_, st = booking("10:30", shop="capedge", user="U2")
_, st = booking("11:00", shop="capedge", user="U3")
check("cap 2: 11:00 overlaps only 1 -> new", st == "new", st)

os.environ["SHOP_CAPACITY"] = "2"
_, st = booking("10:00", shop="capreload", user="U1")
_, st = booking("10:30", shop="capreload", user="U2")
os.environ["SHOP_CAPACITY"] = "1"
_, st = booking("11:00", shop="capreload", user="U3")
check("cap 2 -> 1 without reload: 11:00 -> slot_taken", st == "slot_taken", st)

os.environ["SHOP_CAPACITY"] = "banana"
_, st = booking("10:00", shop="capbanana", user="U1")
_, st = booking("10:30", shop="capbanana", user="U2")
check("cap banana -> 1: 10:30 -> slot_taken", st == "slot_taken", st)

os.environ["SHOP_CAPACITY"] = "0"
_, st = booking("10:00", shop="capzero", user="U1")
_, st = booking("10:30", shop="capzero", user="U2")
zero_taken = st == "slot_taken"
os.environ["SHOP_CAPACITY"] = "-5"
_, st = booking("10:00", shop="capneg", user="U1")
_, st = booking("10:30", shop="capneg", user="U2")
neg_taken = st == "slot_taken"
os.environ.pop("SHOP_CAPACITY", None)
check(
    "cap 0 and -5 fall back to 1 -> slot_taken",
    zero_taken and neg_taken,
    "%s/%s" % (zero_taken, neg_taken),
)

for suffix in ("", "-wal", "-shm"):
    try:
        os.unlink(path + suffix)
    except OSError:
        pass

print("")
print("FAILED:", bad)
raise SystemExit(1 if bad else 0)
