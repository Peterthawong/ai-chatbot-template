import os
import config

os.environ["AAA_WS"] = "   "
os.environ["BBB_REAL"] = "  real  "
got = config._first_env("AAA_MISSING", "AAA_WS", "BBB_REAL")
print("helper:", repr(got))
assert got == "real", got

os.environ["T1_LINE_CHANNEL_ACCESS_TOKEN"] = "   "
os.environ["T1_LINE_CHANNEL_SECRET"] = "   "
try:
    config.get_shop_config("T1")
    raise SystemExit("FAIL: whitespace token accepted (should be 404)")
except Exception as e:
    print("whitespace token -> %s %s" % (type(e).__name__, getattr(e, "status_code", "")))

os.environ["T2_LINE_CHANNEL_ACCESS_TOKEN"] = "  tok  "
os.environ["T2_LINE_CHANNEL_SECRET"] = "  sec  "
cfg = config.get_shop_config("T2")
print("stripped:", repr(cfg["line_token"]), repr(cfg["line_secret"]))
assert cfg["line_token"] == "tok"
assert cfg["line_secret"] == "sec"
print("ALL OK")
