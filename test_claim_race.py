import importlib
import os
import tempfile
import threading

fd, path = tempfile.mkstemp(suffix=".db")
os.close(fd)
os.environ["BOOKING_DB_PATH"] = path
os.environ["SHOP_CAPACITY"] = "1"
os.environ.pop("DEFAULT_SERVICE_MINUTES", None)

import db

importlib.reload(db)
db.init_db()

RESULTS = []


def check(label, ok, detail=""):
    RESULTS.append(bool(ok))
    line = ("PASS  " if ok else "FAIL  ") + label
    if not ok:
        line += "   <- " + repr(detail)[:120]
    print(line)


def booking(when, shop, user, date):
    return db.claim_booking(
        shop,
        user,
        {
            "customer_name": "Race Test",
            "phone": "0800000000",
            "service_name": "cleaning",
            "booking_date": date,
            "booking_time": when,
            "note": "-",
        },
    )


def run_concurrent(shop, when, date, users):
    """Start every thread at the same instant and collect (uid, state) per user."""
    start = threading.Barrier(len(users))
    results = {}
    lock = threading.Lock()

    def worker(user):
        try:
            start.wait(timeout=10)
        except threading.BrokenBarrierError:
            pass
        try:
            uid, state = booking(when, shop, user, date)
        except Exception as exc:  # a lock/serialization error is a failure too
            uid, state = "", "error:%s" % exc
        with lock:
            results[user] = (uid, state)

    threads = [threading.Thread(target=worker, args=(u,), name=u) for u in users]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=20)
    alive = [thread.name for thread in threads if thread.is_alive()]
    return results, alive


# --- 1) force both threads past the slot check before either INSERTs --------
# The wrapper lets both threads finish _slot_taken, then parks them at a
# Barrier(2). On the buggy code both reach the barrier and both INSERT. With a
# write lock the second thread cannot even reach the check, so the first one
# times out (BrokenBarrierError) and the second sees the slot as taken.
original_slot_taken = db._slot_taken
barrier = threading.Barrier(2)


def wrapped_slot_taken(*args, **kwargs):
    taken = original_slot_taken(*args, **kwargs)
    try:
        barrier.wait(timeout=2)
    except threading.BrokenBarrierError:
        pass
    return taken


db._slot_taken = wrapped_slot_taken
try:
    r1, alive1 = run_concurrent(
        "race-barrier", "10:00", "2026-12-10", ["U-race-a", "U-race-b"]
    )
finally:
    db._slot_taken = original_slot_taken

s1 = [state for _, state in r1.values()]
check("test1 barrier: no thread hung", not alive1, alive1)
check("test1 barrier: exactly one new", s1.count("new") == 1, s1)
check("test1 barrier: exactly one slot_taken", s1.count("slot_taken") == 1, s1)

# --- 2) two plain threads, twenty distinct slots ----------------------------
for i in range(20):
    day = "2026-12-%02d" % (i + 1)
    r2, alive2 = run_concurrent(
        "race-loop", "10:00", day, ["U-loop-a", "U-loop-b"]
    )
    s2 = [state for _, state in r2.values()]
    ok = not alive2 and s2.count("new") == 1 and s2.count("slot_taken") == 1
    check("test2 round %02d: one new, one slot_taken" % (i + 1), ok, s2)

# --- 3) capacity two, three threads on one slot ----------------------------
os.environ["SHOP_CAPACITY"] = "2"
r3, alive3 = run_concurrent(
    "race-cap2", "10:00", "2027-01-05", ["U-cap-a", "U-cap-b", "U-cap-c"]
)
s3 = [state for _, state in r3.values()]
check("test3 capacity 2: no thread hung", not alive3, alive3)
check("test3 capacity 2: exactly two new", s3.count("new") == 2, s3)
check("test3 capacity 2: exactly one slot_taken", s3.count("slot_taken") == 1, s3)
os.environ["SHOP_CAPACITY"] = "1"

failed = RESULTS.count(False)
for suffix in ("", "-wal", "-shm"):
    try:
        os.unlink(path + suffix)
    except OSError:
        pass

print("")
print("TOTAL: %d checks, %d failed" % (len(RESULTS), failed))
raise SystemExit(1 if failed else 0)
