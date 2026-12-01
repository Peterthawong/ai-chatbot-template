"""Checks for _fix_relative_day_in_text (today/tomorrow/yesterday/day-after).

Plain script, no pytest: prints PASS/FAIL and exits 1 on any failure.
"""
import datetime

from ai_agent import _fix_relative_day_in_text as f
from ai_agent import _thai_date_display as d
from ai_agent import THAI_TZ

TODAY = datetime.datetime.now(THAI_TZ).date()


def day(offset):
    return TODAY + datetime.timedelta(days=offset)


# (label, word, offset, written_offset, want_fixed)
CASES = [
    ("yesterday wrong", "\u0e40\u0e21\u0e37\u0e48\u0e2d\u0e27\u0e32\u0e19", -1, 0, True),
    ("yesterday short wrong", "\u0e40\u0e21\u0e37\u0e48\u0e2d\u0e27\u0e32\u0e19", -1, 2, True),
    ("yesterday correct", "\u0e40\u0e21\u0e37\u0e48\u0e2d\u0e27\u0e32\u0e19", -1, -1, False),
    ("today wrong", "\u0e27\u0e31\u0e19\u0e19\u0e35\u0e49", 0, 1, True),
    ("today correct", "\u0e27\u0e31\u0e19\u0e19\u0e35\u0e49", 0, 0, False),
    ("tomorrow wrong", "\u0e1e\u0e23\u0e38\u0e48\u0e07\u0e19\u0e35\u0e49", 1, 2, True),
    ("tomorrow correct", "\u0e1e\u0e23\u0e38\u0e48\u0e07\u0e19\u0e35\u0e49", 1, 1, False),
    ("day after wrong", "\u0e21\u0e30\u0e23\u0e37\u0e19\u0e19\u0e35\u0e49", 2, 3, True),
    ("day after correct", "\u0e21\u0e30\u0e23\u0e37\u0e19\u0e19\u0e35\u0e49", 2, 2, False),
]

bad = 0


def check(label, ok, detail=""):
    global bad
    if not ok:
        bad += 1
    print("%s  %-28s %s" % ("PASS" if ok else "FAIL", label, detail))


for label, word, offset, written, want_fixed in CASES:
    prefix = word + "\u0e04\u0e37\u0e2d "
    written_date = d(day(written))
    text = prefix + written_date
    out, fixes = f(text)
    changed = out != text
    expected = prefix + d(day(offset))
    ok = (changed == want_fixed) and (len(fixes) == 1 if want_fixed else len(fixes) == 0)
    if want_fixed:
        ok = ok and (out == expected)
    else:
        ok = ok and (out == text)
    check(label, ok, "fixed=%s tail=%s" % (changed, out[-20:]))

out, fixes = f("\u0e19\u0e31\u0e14\u0e27\u0e31\u0e19\u0e17\u0e35\u0e48 " + d(day(30)))
check("no adverb untouched", fixes == [] and out.endswith(d(day(30))), "")

gap = "\u0e27\u0e31\u0e19\u0e19\u0e35\u0e49\u0e04\u0e37\u0e2d " + d(day(0)) + " \u0e41\u0e25\u0e30 30 \u0e18\u0e31\u0e19\u0e27\u0e32\u0e04\u0e21 2569"
out, fixes = f(gap)
check("far date untouched", "30 \u0e18\u0e31\u0e19\u0e27\u0e32\u0e04\u0e21 2569" in out, "")

out, fixes = f("")
check("empty text", out == "" and fixes == [], "")

src = open("ai_agent.py", encoding="utf-8").read()
check("call site present", src.count("_fix_relative_day_in_text(raw_text)") == 1, "")
check("prompt warns dates", "\u0e2b\u0e49\u0e32\u0e21\u0e40\u0e14\u0e32\u0e08\u0e32\u0e01\u0e04\u0e27\u0e32\u0e21\u0e08\u0e33" in src, "")

print("")
print("FAILED:", bad)
raise SystemExit(1 if bad else 0)