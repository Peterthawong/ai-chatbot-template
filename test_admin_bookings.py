import asyncio
import csv
import io
import os
import tempfile
from datetime import datetime, timedelta, timezone

fd, path = tempfile.mkstemp(suffix=".db")
os.close(fd)
os.environ["BOOKING_DB_PATH"] = path
os.environ["ADMIN_API_KEY"] = "test-admin-key"

import db
import main
from fastapi import HTTPException
from starlette.requests import Request

db.init_db()

RESULTS = []


def check(label, ok, detail=""):
    RESULTS.append(bool(ok))
    line = ("PASS  " if ok else "FAIL  ") + label
    if not ok:
        line += "   <- " + repr(detail)[:70]
    print(line)


def request_with_key(key):
    headers = []
    if key is not None:
        headers.append((b"x-admin-key", key.encode("utf-8")))
    scope = {
        "type": "http",
        "method": "GET",
        "path": "/admin/adminshop/bookings",
        "headers": headers,
        "client": ("testclient", 1),
        "query_string": b"",
    }
    return Request(scope)


def call(fn, *args):
    try:
        return asyncio.run(fn(*args))
    except HTTPException as exc:
        return exc.status_code


TODAY = datetime.now(timezone.utc).date()


def seed(shop, user, name, phone, days, at):
    uid, state = db.claim_booking(
        shop,
        user,
        {
            "customer_name": name,
            "phone": phone,
            "service_name": "cleaning",
            "booking_date": (TODAY + timedelta(days=days)).isoformat(),
            "booking_time": at,
            "note": "-",
        },
    )
    if state == "new":
        db.mark_synced(uid)
    return uid, state


def as_rows(result):
    return result.get("bookings", []) if isinstance(result, dict) else []


uid_a, st_a = seed("adminshop", "U-a", "Ann", "0810000001", 10, "09:00")
uid_b, st_b = seed("adminshop", "U-b", "Ben", "0810000002", 11, "10:00")
uid_d, st_d = seed("adminshop", "U-d", "Dee", "0810000004", 10, "15:00")
uid_c, st_c = seed("adminshop", "U-c", "Cee", "0810000003", 12, "11:00")
db.cancel_booking("adminshop", "U-c")
seed("othershop", "U-o", "Oth", "0810000009", 10, "09:00")

# --- auth -------------------------------------------------------------------
old_key = main.ADMIN_API_KEY
main.ADMIN_API_KEY = ""
try:
    status = call(main.admin_bookings, "adminshop", request_with_key("test-admin-key"))
finally:
    main.ADMIN_API_KEY = old_key
check("no ADMIN_API_KEY -> 403", status == 403, status)

status = call(main.admin_bookings, "adminshop", request_with_key("wrong-key"))
check("wrong key -> 401", status == 401, status)

result = call(main.admin_bookings, "adminshop", request_with_key("test-admin-key"))
check(
    "right key -> 200 with shop_id",
    isinstance(result, dict) and result.get("shop_id") == "adminshop",
    result if not isinstance(result, dict) else result.get("shop_id"),
)

# --- json view --------------------------------------------------------------
bookings = as_rows(result)
check("json: bookings is a list of 3", isinstance(bookings, list) and len(bookings) == 3, len(bookings))
check(
    "json: default hides cancelled",
    all(row["status"] != "cancelled" for row in bookings),
    [row["status"] for row in bookings],
)

result_all = call(main.admin_bookings, "adminshop", request_with_key("test-admin-key"), True)
rows_all = as_rows(result_all)
check(
    "json: include_cancelled shows cancelled",
    len(rows_all) == 4 and any(row["status"] == "cancelled" for row in rows_all),
    [row["status"] for row in rows_all],
)

order = [(row["booking_date"], row["booking_time"]) for row in bookings]
check("json: date DESC then time DESC", order == sorted(order, reverse=True), order)

check(
    "json: other shop excluded",
    all(row["shop_id"] == "adminshop" for row in bookings),
    sorted({row["shop_id"] for row in bookings}),
)

empty = call(main.admin_bookings, "nosuchshop", request_with_key("test-admin-key"))
check(
    "json: unknown shop -> count 0",
    isinstance(empty, dict) and empty.get("count") == 0 and empty.get("bookings") == [],
    empty,
)

limited = call(main.admin_bookings, "adminshop", request_with_key("test-admin-key"), False, 1)
rows_limited = as_rows(limited)
check(
    "json: limit=1 -> one newest row",
    len(rows_limited) == 1 and rows_limited[0]["customer_name"] == "Ben",
    [row["customer_name"] for row in rows_limited],
)

# --- csv view ---------------------------------------------------------------
csv_resp = call(main.admin_bookings_csv, "adminshop", request_with_key("test-admin-key"))
body = csv_resp.body.decode("utf-8")
text = body[1:] if body.startswith("\ufeff") else body
rows = list(csv.reader(io.StringIO(text)))
expected_header = [
    "booking_date",
    "booking_time",
    "customer_name",
    "phone",
    "service_name",
    "status",
    "note",
]

check("csv: header", rows[0] == expected_header, rows[0] if rows else None)
check("csv: rows match the filtered json", len(rows) - 1 == len(bookings), (len(rows) - 1, len(bookings)))
check(
    "csv: content-type",
    csv_resp.headers.get("content-type") == "text/csv; charset=utf-8",
    csv_resp.headers.get("content-type"),
)
check(
    "csv: attachment filename",
    csv_resp.headers.get("content-disposition") == 'attachment; filename="adminshop-bookings.csv"',
    csv_resp.headers.get("content-disposition"),
)
check("csv: starts with BOM", body.startswith("\ufeff"), body[:1].encode("unicode_escape"))

for suffix in ("", "-wal", "-shm"):
    try:
        os.unlink(path + suffix)
    except OSError:
        pass

failed = RESULTS.count(False)
print("")
print("TOTAL: %d checks, %d failed" % (len(RESULTS), failed))
raise SystemExit(1 if failed else 0)
