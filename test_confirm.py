from ai_agent import _looks_like_confirm as f, _normalize_thai as n

CASES = [
    ("\u0e22\u0e37\u0e19\u0e22\u0e31\u0e19", True),
    ("\u0e22\u0e37\u0e19\u0e22\u0e31\u0e19\u0e04\u0e34\u0e27", True),
    ("\u0e04\u0e31\u0e1a \u0e22\u0e37\u0e19\u0e22\u0e31\u0e19", True),
    ("\u0e42\u0e2d\u0e40\u0e04\u0e04\u0e23\u0e31\u0e1a \u0e22\u0e37\u0e19\u0e22\u0e31\u0e19", True),
    ("\u0e22\u0e31\u0e07\u0e44\u0e21\u0e48\u0e22\u0e37\u0e19\u0e22\u0e31\u0e19", False),
    ("\u0e02\u0e2d\u0e41\u0e01\u0e49\u0e40\u0e27\u0e25\u0e32", False),
    ("\u0e02\u0e2d\u0e1a\u0e04\u0e38\u0e13", False),
    ("\u0e2d\u0e2d\u0e40\u0e04\u0e04\u0e23\u0e31\u0e1a!", True),
]

bad = 0
for text, want in CASES:
    got = f(text)
    ok = (got == want)
    if not ok:
        bad += 1
    print("%s  want=%-5s got=%-5s  %r" % ("PASS" if ok else "FAIL", want, got, text))

print("")
print("normalized sample:", repr(n("\u0e22\u0e37\u0e19\u0e22\u0e31\u0e19\u0e04\u0e48\u0e30!!")))
print("FAILED:", bad)
raise SystemExit(1 if bad else 0)
