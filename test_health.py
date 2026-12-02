import asyncio
import logging
import os
import tempfile

fd, path = tempfile.mkstemp(suffix=".db")
os.close(fd)
os.environ["BOOKING_DB_PATH"] = path
os.environ["SHADOW_COMMITS"] = "1"

import db
import ai_agent

db.init_db()
db.append_commit("sV", "ai", "U1", "CREATE", {"a": 1})
db.append_commit("sV", "ai", "U1", "RESCHEDULE", {"a": 2}, prev_state={"a": 1})
ai_agent._SHADOW_COMMITS_COUNTER["ok"] = 3
ai_agent._SHADOW_COMMITS_COUNTER["error"] = 1

import main

RESULTS = []


def check(label, ok, detail=""):
    RESULTS.append(bool(ok))
    line = ("PASS  " if ok else "FAIL  ") + label
    if not ok:
        line += "   <- " + repr(detail)[:60]
    print(line)


class _Grab(logging.Handler):
    def __init__(self):
        super().__init__()
        self.lines = []

    def emit(self, record):
        self.lines.append(record.getMessage())


grab = _Grab()
root = logging.getLogger()
root.addHandler(grab)
root.setLevel(logging.INFO)

res = asyncio.run(main.shop_health("default"))
check("health: shadow enabled", res.get("shadow_commits_enabled") == 1, res.get("shadow_commits_enabled"))
check("health: shadow ok", res.get("shadow_commits_ok") == 3, res.get("shadow_commits_ok"))
check("health: shadow error", res.get("shadow_commits_error") == 1, res.get("shadow_commits_error"))
check("health: commits total", res.get("commits_total") == 2, res.get("commits_total"))
check("health: push_sent kept", res.get("push_sent") == 0, res.get("push_sent"))
check("health: pending_sync kept", res.get("pending_sync") == 0, res.get("pending_sync"))

grab.lines.clear()
asyncio.run(main.log_shops_on_startup())
joined = "\n".join(grab.lines)
check("startup: flag on logged", "shadow commits enabled=1" in joined, grab.lines[-3:])
check("startup: rows logged", "appointment_commits rows: 2" in joined, grab.lines[-3:])

os.environ["SHADOW_COMMITS"] = "0"
grab.lines.clear()
asyncio.run(main.log_shops_on_startup())
check("startup: flag off logged", "shadow commits enabled=0" in "\n".join(grab.lines), grab.lines[-3:])

root.removeHandler(grab)
os.unlink(path)

failed = RESULTS.count(False)
print("")
print("TOTAL: %d checks, %d failed" % (len(RESULTS), failed))
raise SystemExit(1 if failed else 0)
