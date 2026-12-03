import os
import tempfile
from pathlib import Path

fd, path = tempfile.mkstemp(suffix=".db")
os.close(fd)
os.environ["BOOKING_DB_PATH"] = path

import db
import set_service_duration as S

db.init_db()

bad = 0


def check(label, ok, detail=""):
    global bad
    if not ok:
        bad += 1
    print("%s  %-52s %s" % ("PASS" if ok else "FAIL", label, detail))


def rejects(fn, *args):
    try:
        fn(*args)
    except ValueError:
        return True
    return False


def main_code(args):
    try:
        return S.main(args)
    except SystemExit as exc:
        return exc.code


# --- argument parsing -------------------------------------------------------
check("minutes: 45 -> 45", S.parse_minutes("45") == 45, S.parse_minutes("45"))
check("minutes: surrounding spaces ok", S.parse_minutes(" 30 ") == 30)
check("minutes: 0 rejected", rejects(S.parse_minutes, "0"))
check("minutes: negative rejected", rejects(S.parse_minutes, "-5"))
check("minutes: text rejected", rejects(S.parse_minutes, "soon"))
check("minutes: above one day rejected", rejects(S.parse_minutes, str(S.MAX_MINUTES + 1)))
check("minutes: exactly one day accepted", S.parse_minutes(str(S.MAX_MINUTES)) == S.MAX_MINUTES)
check("shop: lowercased and trimmed", S.normalize_shop("  Default ") == "default")
check("shop: empty rejected", rejects(S.normalize_shop, "  "))
check("service: trimmed", S.normalize_service("  cleaning ") == "cleaning")
check("service: empty rejected", rejects(S.normalize_service, ""))

# --- table writes -----------------------------------------------------------
with db._connect() as conn:
    check("set: first write creates", S.set_service(conn, "default", "cleaning", 45) == "created")
    check("set: value readable", S._fetch(conn, "default", "cleaning")[0] == 45)
    check("set: second write updates", S.set_service(conn, "default", "cleaning", 60) == "updated")
    check("set: no duplicate row", len(S.list_services(conn, "default")) == 1, S.list_services(conn, "default"))
    S.set_service(conn, "default", "x-ray", 20)
    S.set_service(conn, "other", "cleaning", 30)
    check("list: per shop sorted", S.list_services(conn, "default") == [
        ("default", "cleaning", 60),
        ("default", "x-ray", 20),
    ], S.list_services(conn, "default"))
    check("list: all shops", len(S.list_services(conn)) == 3, S.list_services(conn))
    check("slot check reads the stored value", db._service_minutes(conn, "default", "x-ray") == 20)
    check("delete: existing row removed", S.delete_service(conn, "default", "x-ray") is True)
    check("delete: row is gone", S._fetch(conn, "default", "x-ray") is None)
    check("delete: unknown row reports false", S.delete_service(conn, "default", "x-ray") is False)
    check("deleted service falls back to default", db._service_minutes(conn, "default", "x-ray") == 60)

# --- CLI behaviour ----------------------------------------------------------
check("cli: set returns 0", main_code(["--shop", "Default", "--service", "filling", "--minutes", "90"]) == 0)
with db._connect() as conn:
    check("cli: shop stored lowercase", S._fetch(conn, "default", "filling")[0] == 90)
check("cli: missing minutes exits 2", main_code(["--shop", "default", "--service", "filling"]) == 2)
check("cli: missing service exits 2", main_code(["--shop", "default", "--minutes", "30"]) == 2)
check("cli: bad minutes exits 2", main_code(["--shop", "default", "--service", "x", "--minutes", "0"]) == 2)
check("cli: list returns 0", main_code(["--list"]) == 0)

real_path = S.db.DB_PATH
S.db.DB_PATH = Path(path + ".missing")
try:
    missing_code = main_code(["--list"])
finally:
    S.db.DB_PATH = real_path
check("cli: missing database refused", missing_code == 1, missing_code)

for suffix in ("", "-wal", "-shm"):
    try:
        os.unlink(path + suffix)
    except OSError:
        pass

print("")
print("FAILED:", bad)
raise SystemExit(1 if bad else 0)
