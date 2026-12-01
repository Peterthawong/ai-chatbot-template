"""Regression tests for the FB-04 / FB-07 reply guard (ai_agent._guard_risky_reply).

Plain script, no pytest: prints PASS/FAIL and exits 1 on any failure.
Thai text is written as \\uXXXX escapes so the file stays ASCII-safe.
"""
import os

import ai_agent as a

G = a._guard_risky_reply
PRICE_MSG = a._MSG_PRICE_GUARD_CUSTOMER
MEDICAL_MSG = a._MSG_MEDICAL_GUARD_CUSTOMER

# (label, text, env overrides, want_kind, want_changed)
CASES = [
    ("price digits+baht warn", "\u0e23\u0e32\u0e04\u0e32 500 \u0e1a\u0e32\u0e17", {}, "price", False),
    ("price no space", "500\u0e1a\u0e32\u0e17", {}, "price", False),
    ("price percent", "\u0e25\u0e14 20%", {}, "price", False),
    ("price free word", "\u0e42\u0e1b\u0e23\u0e19\u0e35\u0e49\u0e1f\u0e23\u0e35\u0e04\u0e48\u0e30", {}, "price", False),
    ("price block mode", "\u0e23\u0e32\u0e04\u0e32 500 \u0e1a\u0e32\u0e17", {"PRICE_GUARD_MODE": "block"}, "price", True),
    ("price off mode", "\u0e23\u0e32\u0e04\u0e32 500 \u0e1a\u0e32\u0e17", {"PRICE_GUARD_MODE": "off"}, "", False),
    ("price unknown mode=warn", "\u0e23\u0e32\u0e04\u0e32 500 \u0e1a\u0e32\u0e17", {"PRICE_GUARD_MODE": "banana"}, "price", False),
    ("medical default block", "\u0e1b\u0e27\u0e14\u0e2b\u0e31\u0e27\u0e01\u0e34\u0e19\u0e22\u0e32\u0e2d\u0e30\u0e44\u0e23\u0e14\u0e35", {}, "medical", True),
    ("medical diagnose word", "\u0e2b\u0e21\u0e2d\u0e27\u0e34\u0e19\u0e34\u0e08\u0e09\u0e31\u0e22\u0e27\u0e48\u0e32\u0e40\u0e1b\u0e47\u0e19\u0e2d\u0e30\u0e44\u0e23", {}, "medical", True),
    ("medical spaced words", "\u0e01\u0e34\u0e19 \u0e22\u0e32 \u0e2d\u0e30\u0e44\u0e23", {}, "medical", True),
    ("medical warn mode", "\u0e01\u0e34\u0e19\u0e22\u0e32\u0e2d\u0e30\u0e44\u0e23", {"MEDICAL_GUARD_MODE": "warn"}, "medical", False),
    ("medical off mode", "\u0e01\u0e34\u0e19\u0e22\u0e32\u0e2d\u0e30\u0e44\u0e23", {"MEDICAL_GUARD_MODE": "off"}, "", False),
    ("medical beats price", "\u0e01\u0e34\u0e19\u0e22\u0e32\u0e2d\u0e30\u0e44\u0e23 \u0e23\u0e32\u0e04\u0e32 500 \u0e1a\u0e32\u0e17", {}, "medical", True),
    ("clean chit-chat", "\u0e2a\u0e27\u0e31\u0e2a\u0e14\u0e35\u0e04\u0e48\u0e30 \u0e1e\u0e23\u0e38\u0e48\u0e07\u0e19\u0e35\u0e49\u0e27\u0e48\u0e32\u0e07\u0e44\u0e2b\u0e21", {}, "", False),
    ("empty text", "", {}, "", False),
    ("english only", "hello 500 baht", {}, "", False),
    ("newline compact", "\u0e23\u0e32\u0e04\u0e32\n500\n\u0e1a\u0e32\u0e17", {}, "price", False),
]

BOOKING_SUMMARY = (
    "\u0e0a\u0e37\u0e48\u0e2d\u0e25\u0e39\u0e01\u0e04\u0e49\u0e32: \u0e2a\u0e21\u0e0a\u0e32\u0e22\n"
    "\u0e40\u0e1a\u0e2d\u0e23\u0e4c\u0e42\u0e17\u0e23: 0812345678\n"
    "\u0e27\u0e31\u0e19-\u0e40\u0e27\u0e25\u0e32: 5 \u0e18\u0e31\u0e19\u0e27\u0e32\u0e04\u0e21 2569 \u0e40\u0e27\u0e25\u0e32 10:00"
)

bad = 0


def check(label, ok, detail=""):
    global bad
    if not ok:
        bad += 1
    print("%s  %-30s %s" % ("PASS" if ok else "FAIL", label, detail))


def call(text, env):
    saved = {}
    for key, val in env.items():
        saved[key] = os.environ.get(key)
        os.environ[key] = val
    try:
        return G(text)
    finally:
        for key, val in saved.items():
            if val is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = val


for label, text, env, want_kind, want_changed in CASES:
    out, kind, mode = call(text, env)
    changed = out != text
    ok = (kind == want_kind) and (changed == want_changed)
    check(label, ok, "kind=%-7s changed=%-5s mode=%s" % (kind, changed, mode))

out, kind, mode = call("\u0e23\u0e32\u0e04\u0e32 500 \u0e1a\u0e32\u0e17", {"PRICE_GUARD_MODE": "block"})
check("price block uses guard text", out == PRICE_MSG, "same=%s" % (out == PRICE_MSG))

out, kind, mode = call("\u0e01\u0e34\u0e19\u0e22\u0e32\u0e2d\u0e30\u0e44\u0e23", {"MEDICAL_GUARD_MODE": "block"})
check("medical block uses guard text", out == MEDICAL_MSG, "same=%s" % (out == MEDICAL_MSG))

out, kind, mode = call(BOOKING_SUMMARY, {})
check("booking summary not tripped", kind == "" and out == BOOKING_SUMMARY, "kind=%r" % (kind,))

for name, msg in (("price", PRICE_MSG), ("medical", MEDICAL_MSG)):
    check("guard msg %s non-empty" % name, bool(msg.strip()), "")
    check("guard msg %s no placeholder" % name, "%(" not in msg, "")

src = open("ai_agent.py", encoding="utf-8").read()
ANCHOR = "    if raw_text and not has_booking_action:"
check("guard call anchor count 1", src.count(ANCHOR) == 1, "count=%d" % src.count(ANCHOR))
check("guard skips booking path", "not has_booking_action" in ANCHOR, "")

print("")
print("FAILED:", bad)
raise SystemExit(1 if bad else 0)
