import os
import tempfile

_tmp = tempfile.mkdtemp(prefix="datecheck_")
os.environ["BOOKING_DB_PATH"] = os.path.join(_tmp, "check.db")

import ai_agent as A

FAILS = []


def check(name, cond, got=""):
    if cond:
        print("ok   -", name)
    else:
        print("FAIL -", name, "->", repr(got))
        FAILS.append(name)


THAI_1DEC = "1 \u0e18\u0e31\u0e19\u0e27\u0e32\u0e04\u0e21 \u0e1e.\u0e28. 2569"
PD = "\u0e1e.\u0e28."
FORBID = "\u0e2b\u0e49\u0e32\u0e21\u0e1e\u0e34\u0e21\u0e1e\u0e4c"

check("display: iso -> thai", A._thai_date_display("2026-12-01") == THAI_1DEC, A._thai_date_display("2026-12-01"))
check("display: none -> dash", A._thai_date_display(None) == "-", A._thai_date_display(None))
check("display: junk kept", A._thai_date_display("soon") == "soon", A._thai_date_display("soon"))

summary = A._booking_summary({
    "customer_name": "Au",
    "phone": "0899999999",
    "service_name": "x",
    "booking_date": "2026-12-01",
    "booking_time": "15:30",
    "note": "-",
})
check("summary: thai date present", THAI_1DEC in summary, summary)
check("summary: no iso leaked", "2026-12-01" not in summary, summary)

check("storage: iso passthrough", A._parse_booking_date("2026-12-01").isoformat() == "2026-12-01")
check("storage: be converted", A._parse_booking_date("2569-12-05").isoformat() == "2026-12-05")
check("time parser untouched", A._parse_booking_time("15.30") == "15:30")

good = 'x [BOOKING_DRAFT:{"customer_name":"Au","phone":"0899999999","booking_date":"2026-12-01","booking_time":"15:30","note":"-"}]'
plain = A._draft_from_text(good)
check("draft: plain tag", plain is not None and plain.get("booking_date") == "2026-12-01", plain)
check("draft: space after colon", A._draft_from_text('x [BOOKING_DRAFT: {"a":"1"}]') is not None)
check("draft: truncated refused", A._draft_from_text('x [BOOKING_DRAFT:{"a":"1"') is None)
check("strip: plain tag gone", "BOOKING_DRAFT" not in A._strip_draft_tag(good))

rich = 'ok [BOOKING_DRAFT: {"note":"a]b","phone":"0812345678"}]'
check("strip: ] inside json string", A._strip_draft_tag(rich).strip() == "ok", A._strip_draft_tag(rich))

leak = "\u0e19\u0e31\u0e14 2026\u201112\u201101 15:30"
converted = A._thai_dates_in_text(leak)
check("net: non-breaking hyphen", THAI_1DEC in converted, converted)
check("net: iso removed", "2026" not in converted, converted)
check("net: phone untouched", A._thai_dates_in_text("089-999-9999") == "089-999-9999")

key = ("demo", "U1")
A.PENDING_BOOKINGS.pop(key, None)
A.CHAT_HISTORIES[key] = [{"role": "user", "text": "x"}, {"role": "model", "text": good}]
check("recover: draft from history", A._ensure_draft(key) is True)
check("recover: value stored", (A.PENDING_BOOKINGS.get(key) or {}).get("booking_date") == "2026-12-01", A.PENDING_BOOKINGS.get(key))

check("prompt: rule updated", FORBID in A._DATE_RULE and PD in A._DATE_RULE)

print("")
print("FAILED:", len(FAILS))
raise SystemExit(1 if FAILS else 0)