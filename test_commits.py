import importlib
import os
import sqlite3
import tempfile

fd, path = tempfile.mkstemp(suffix=".db")
os.close(fd)
os.environ["BOOKING_DB_PATH"] = path

import db

importlib.reload(db)
db.init_db()

bad = 0


def check(label, ok, detail=""):
    global bad
    if not ok:
        bad += 1
    print("%s  %-38s %s" % ("PASS" if ok else "FAIL", label, detail))


def expect_error(fn):
    try:
        fn()
        return ""
    except Exception as e:
        return "%s: %s" % (type(e).__name__, str(e)[:40])


def query(sql, args=()):
    with db._connect() as conn:
        return conn.execute(sql, args).fetchall()


def raw_exec(sql, args=(), fk=True):
    conn = sqlite3.connect(path, timeout=5.0)
    try:
        if fk:
            conn.execute("PRAGMA foreign_keys = ON")
        conn.execute(sql, args)
        conn.commit()
    finally:
        conn.close()


STATE = {"date": "2026-12-10", "time": "10:00"}

cid1, st1 = db.append_commit("s1", "ai", "U1", "CREATE", STATE, prev_state=None)
check("first commit new", st1 == "new", st1)
cid2, st2 = db.append_commit("s1", "ai", "U1", "RESCHEDULE", {"date": "2026-12-11"}, prev_state=STATE)
check("second commit new", st2 == "new", st2)
check("parent links to first", db.latest_commit("s1")["parent_commit_id"] == cid1, "")

cid3, st3 = db.append_commit("s1", "ai", "U1", "RESCHEDULE", {"date": "2026-12-11"}, prev_state=STATE)
check("same payload replayed", st3 == "replayed", st3)
check("replay returns original id", cid3 == cid2, "")
check("replay did not grow ledger", db.commit_count("s1") == 2, db.commit_count("s1"))

db.append_commit("s2", "ai", "U1", "AMEND_NOTE", {"n": 2}, idempotency_key="fixed-key")
dup = db.append_commit("s3", "ai", "U1", "AMEND_NOTE", {"n": 3}, idempotency_key="fixed-key")
check("duplicate key replays", dup[1] == "replayed", dup[1])
err = expect_error(lambda: raw_exec("UPDATE appointment_commits SET actor_id='x'"))
check("UPDATE aborts (trigger)", "append-only" in err, err)

err = expect_error(lambda: raw_exec("DELETE FROM appointment_commits"))
check("DELETE aborts (trigger)", "append-only" in err, err)

err = expect_error(lambda: db.append_commit("s9", "robot", "U1", "CREATE", STATE))
check("bad actor rejected", "IntegrityError" in err, err)

err = expect_error(lambda: db.append_commit("s9", "ai", "U1", "FLY", STATE))
check("bad action rejected", "IntegrityError" in err, err)

err = expect_error(lambda: db.append_commit("", "ai", "U1", "CREATE", STATE))
check("empty stream rejected", "IntegrityError" in err, err)
err = expect_error(lambda: raw_exec("INSERT INTO appointment_commits (commit_id, parent_commit_id, stream_id, actor_type, actor_id, action, new_state, validation_hash, rules_version, idempotency_key) VALUES ('y','nope','s1','ai','U1','CREATE','{}','h','v','k-y')"))
check("missing parent fk rejected", "IntegrityError" in err, err)

with db._connect() as conn:
    fk_on = conn.execute("PRAGMA foreign_keys").fetchone()[0]
check("db connection enforces fk", fk_on == 1, fk_on)

rows = query("SELECT COUNT(*) AS n FROM v_appointment_current_state WHERE appointment_id='s1'")
check("view one row per stream", rows[0]["n"] == 1, rows[0]["n"])

noop = db.append_commit("s1", "admin", "A1", "AMEND_NOTE", {"note": "x"}, prev_state={"note": "x"})
check("no-op commit allowed", noop[1] == "new", noop[1])
rows = query("SELECT COUNT(*) AS n FROM v_appointment_current_state WHERE appointment_id='s1'")
check("view still one row", rows[0]["n"] == 1, rows[0]["n"])
with db._connect() as conn:
    conn.execute("INSERT INTO appointment_commits (commit_id, stream_id, actor_type, actor_id, action, new_state, validation_hash, rules_version, idempotency_key) VALUES ('z1','sT','ai','U1','CREATE','{}','h','v','k-z1')")
    conn.execute("INSERT INTO appointment_commits (commit_id, stream_id, actor_type, actor_id, action, new_state, validation_hash, rules_version, idempotency_key) VALUES ('z2','sT','ai','U1','CREATE','{}','h','v','k-z2')")
rows = query("SELECT COUNT(*) AS n FROM v_appointment_current_state WHERE appointment_id='sT'")
check("same-timestamp stream one row", rows[0]["n"] == 1, rows[0]["n"])

os.unlink(path)
print("")
print("FAILED:", bad)
raise SystemExit(1 if bad else 0)
