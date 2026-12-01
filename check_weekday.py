import os
import tempfile

_tmp = tempfile.mkdtemp(prefix="weekday_")
os.environ["BOOKING_DB_PATH"] = os.path.join(_tmp, "check.db")

import ai_agent as A

FAILS = []


def check(name, cond, got=""):
    if cond:
        print("ok   -", name)
    else:
        print("FAIL -", name, "->", repr(got))
        FAILS.append(name)


TUE = "\u0e2d\u0e31\u0e07\u0e04\u0e32\u0e23"
THU = "\u0e1e\u0e24\u0e2b\u0e31\u0e2a\u0e1a\u0e14\u0e35"
MON = "\u0e08\u0e31\u0e19\u0e17\u0e23\u0e4c"

check("1 Dec 2026 is Tuesday", A._date_spans("1 \u0e18\u0e31\u0e19\u0e27\u0e32\u0e04\u0e21 \u0e1e.\u0e28. 2569")[0][2] == TUE)
check("30 Nov 2026 is Monday", A._date_spans("2026-11-30")[0][2] == MON)

real = "\u0e27\u0e31\u0e19\u0e17\u0e35\u0e48: 1 \u0e18\u0e31\u0e19\u0e27\u0e32\u0e04\u0e21 \u0e1e.\u0e28. 2569 (\u0e27\u0e31\u0e19" + THU + ")"
fixed = A._fix_weekday_in_text(real)
check("wrong weekday corrected", TUE in fixed and THU not in fixed, fixed)

good = "\u0e27\u0e31\u0e19" + TUE + "\u0e17\u0e35\u0e48 1 \u0e18\u0e31\u0e19\u0e27\u0e32\u0e04\u0e21 \u0e1e.\u0e28. 2569"
check("correct weekday kept", A._fix_weekday_in_text(good) == good, A._fix_weekday_in_text(good))

check("no date -> untouched", A._fix_weekday_in_text("\u0e27\u0e31\u0e19" + THU) == "\u0e27\u0e31\u0e19" + THU)

check("phone with hyphen", A._phone_digits("089-999-9999") is True)
check("phone with nb-hyphen", A._phone_digits("089\u2011999\u20119999") is True)
check("phone plain", A._phone_digits("0899999999") is True)
check("phone short rejected", A._phone_digits("089-999") is False)
check("no phone", A._phone_digits("สวัสดีค่ะ") is False)

print("")
print("FAILED:", len(FAILS))
raise SystemExit(1 if FAILS else 0)