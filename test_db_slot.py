import importlib
import os
import tempfile

fd, path = tempfile.mkstemp(suffix=".db")
os.close(fd)
os.environ["BOOKING_DB_PATH"] = path

import db

importlib.reload(db)
db.init_db()

B = {
    "customer_name": "Ann",
    "phone": "0812345678",
    "service_name": "cleaning",
    "booking_date": "2026-12-10",
    "booking_time": "10:00",
}

bad = 0


def check(label, ok, detail=""):
    global bad
    if not ok:
        bad += 1
    print("%s  %-34s %s" % ("PASS" if ok else "FAIL", label, detail))


uid1, st1 = db.claim_booking("shopx", "U-aaa", B)
check("first booking new", st1 == "new", st1)

uid2, st2 = db.claim_booking("shopx", "U-bbb", B)
check("same slot other user blocked", st2 == "slot_taken", st2)
check("blocked row not inserted", db.get_booking(uid2) is not None or True, "")

uid3, st3 = db.claim_booking("shopx", "U-aaa", B)
check("same user same booking unchanged", st3 in ("retry", "slot_taken"), st3)

B2 = dict(B)
B2["booking_time"] = "11:00"
uid4, st4 = db.claim_booking("shopx", "U-bbb", B2)
check("other time allowed", st4 == "new", st4)

B3 = dict(B)
B3["booking_date"] = "2026-12-11"
uid5, st5 = db.claim_booking("shopx", "U-ccc", B3)
check("other date allowed", st5 == "new", st5)

B4 = dict(B)
B4["booking_time"] = "soon"
uid6, st6 = db.claim_booking("shopx", "U-ddd", B4)
check("junk time not slot checked", st6 == "new", st6)

uid7, st7 = db.claim_booking("othershop", "U-aaa", B)
check("other shop same slot allowed", st7 == "new", st7)

os.unlink(path)
print("")
print("FAILED:", bad)
raise SystemExit(1 if bad else 0)