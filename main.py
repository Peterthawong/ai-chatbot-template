import asyncio
import csv
import io
import logging
import os
import secrets
import time

from fastapi import FastAPI, Request, HTTPException
from fastapi.responses import JSONResponse, Response
from linebot.v3 import WebhookParser
from linebot.v3.exceptions import InvalidSignatureError
from linebot.v3.messaging import (
    AsyncApiClient,
    AsyncMessagingApi,
    Configuration,
    ReplyMessageRequest,
    PushMessageRequest,
    TextMessage
)
from linebot.v3.webhooks import MessageEvent, TextMessageContent
import db
import ai_agent
from ai_agent import SYSTEM_ERROR_REPLY, BOOKING_SAVE_TIMEOUT
from sheets_service import save_booking_to_sheets
from config import discover_shop_ids, get_shop_config, inspect_shop_env
from logging_config import setup_logging
from ai_agent import ask_shop_ai, clear_knowledge_cache

setup_logging()
logger = logging.getLogger(__name__)

app = FastAPI(title="Multi-Tenant AI Chatbot Engine")

PUSH_COUNTER = {}
RATE_USER_PER_MIN = int(os.getenv("RATE_USER_PER_MIN", "15"))
RATE_SHOP_PER_MIN = int(os.getenv("RATE_SHOP_PER_MIN", "150"))
RATE_NOTICE_INTERVAL = float(os.getenv("RATE_NOTICE_INTERVAL", "30"))

_USER_HITS = {}
_SHOP_HITS = {}
_RATE_NOTICE_TS = {}

_MSG_RATE_LIMITED = (
    "\u0e1e\u0e34\u0e21\u0e1e\u0e4c\u0e16\u0e35\u0e48\u0e40\u0e01\u0e34\u0e19\u0e44\u0e1b\u0e19\u0e30\u0e04\u0e30 \uD83D\uDE4F\n"
    "\u0e01\u0e23\u0e38\u0e13\u0e32\u0e23\u0e2d\u0e2a\u0e31\u0e01\u0e04\u0e23\u0e39\u0e48\u0e41\u0e25\u0e49\u0e27\u0e1e\u0e34\u0e21\u0e1e\u0e4c\u0e43\u0e2b\u0e21\u0e48\u0e2d\u0e35\u0e01\u0e04\u0e23\u0e31\u0e49\u0e07\u0e19\u0e30\u0e04\u0e30"
)


def _rate_allow(bucket: dict, key: str, limit: int, now: float) -> tuple:
    """Fixed-window counter. Returns (allowed, retry_after_seconds)."""
    window = int(now // 60)
    entry = bucket.get(key)
    if entry is None or entry[0] != window:
        bucket[key] = (window, 1)
        return True, 0
    if entry[1] < limit:
        bucket[key] = (window, entry[1] + 1)
        return True, 0
    return False, int(60 - (now % 60)) + 1


def _should_notify_rate(shop_id: str, user_id: str, now: float) -> bool:
    key = shop_id + "|" + user_id
    last = _RATE_NOTICE_TS.get(key, 0.0)
    if now - last < RATE_NOTICE_INTERVAL:
        return False
    _RATE_NOTICE_TS[key] = now
    return True


def _prune_rate_buckets(now: float) -> None:
    window = int(now // 60)
    for bucket in (_USER_HITS, _SHOP_HITS):
        stale = [k for k, v in bucket.items() if v[0] != window]
        for k in stale:
            bucket.pop(k, None)


PENDING_ALERT_TS = {}
ADMIN_API_KEY = os.getenv("ADMIN_API_KEY", "").strip()
PENDING_ALERT_INTERVAL = int(os.getenv("PENDING_ALERT_INTERVAL", "3600"))

@app.get("/")
async def health_check():
    return {"status": "ok", "service": "AI Chatbot Template Running"}

async def _notify_admins_of_failure(config, reason, exc):
    if not config.get("admin_ids") or not config.get("line_token"):
        return
    text = (
        "\u26a0\ufe0f \u0e23\u0e30\u0e1a\u0e1a\u0e02\u0e31\u0e14\u0e02\u0e49\u0e2d\u0e07 [%s]\n"
        "\u0e2a\u0e32\u0e40\u0e2b\u0e15\u0e38: %s\n"
        "\u0e1b\u0e23\u0e30\u0e40\u0e20\u0e17: %s"
    ) % (config.get("shop_name", "-"), reason[:120], type(exc).__name__)
    try:
        line_config = Configuration(access_token=config["line_token"])
        async with AsyncApiClient(line_config) as api_client:
            api = AsyncMessagingApi(api_client)
            for admin_id in config["admin_ids"]:
                await api.push_message(PushMessageRequest(to=admin_id, messages=[TextMessage(text=text)]))
                PUSH_COUNTER[config["shop_id"]] = PUSH_COUNTER.get(config["shop_id"], 0) + 1
    except Exception as notify_exc:
        logger.error("[%s] admin failure notification failed: %r", config.get("shop_id", "-"), notify_exc)


@app.exception_handler(Exception)
async def unhandled_error_handler(request: Request, exc: Exception):
    path = request.url.path
    logger.exception("unhandled error on %s", path)

    parts = [p for p in path.split("/") if p]
    shop_id = parts[1] if len(parts) >= 2 and parts[0] == "bot" else ""

    shop_config = None
    if shop_id:
        try:
            shop_config = get_shop_config(shop_id)
        except Exception:
            shop_config = None

    reply_token = ""
    try:
        body = await request.json()
    except Exception:
        body = {}
    if isinstance(body, dict):
        for event in body.get("events", []):
            if isinstance(event, dict) and event.get("replyToken"):
                reply_token = event["replyToken"]
                break

    reply_sent = False
    if shop_config and reply_token:
        try:
            line_config = Configuration(access_token=shop_config["line_token"])
            async with AsyncApiClient(line_config) as api_client:
                api = AsyncMessagingApi(api_client)
                await api.reply_message(
                    ReplyMessageRequest(
                        reply_token=reply_token,
                        messages=[TextMessage(text=SYSTEM_ERROR_REPLY)],
                    )
                )
            reply_sent = True
            logger.info("[%s] sent system-error reply to customer", shop_id)
        except Exception as reply_exc:
            logger.error("[%s] failed to send system-error reply: %r", shop_id, reply_exc)

    if shop_config and os.getenv("ALERT_ON_ERROR", "true").strip().lower() in ("true", "1", "yes", "on"):
        await _notify_admins_of_failure(shop_config, "webhook " + path, exc)

    return JSONResponse(
        status_code=200,
        content={"status": "handled", "reply_sent": reply_sent, "shop_id": shop_id},
    )


async def _maybe_alert_pending(config, error_text: str) -> None:
    """Warn admins that bookings are stuck in DB, at most once per interval per shop."""
    shop_id = config["shop_id"]
    now = time.time()
    last = PENDING_ALERT_TS.get(shop_id, 0)
    if now - last < PENDING_ALERT_INTERVAL:
        logger.info("[%s] pending alert suppressed (interval)", shop_id)
        return

    try:
        import db

        count = db.pending_count(shop_id)
    except Exception as exc:
        logger.error("[%s] cannot read pending count: %r", shop_id, exc)
        return

    if count <= 0:
        return
    if not config.get("admin_ids") or not config.get("line_token"):
        return

    text = (
        "\u26a0\ufe0f \u0e21\u0e35\u0e04\u0e34\u0e27\u0e04\u0e49\u0e32\u0e07\u0e2a\u0e48\u0e07\u0e40\u0e02\u0e49\u0e32 Google Sheets \u0e44\u0e21\u0e48\u0e2a\u0e33\u0e40\u0e23\u0e47\u0e08 %d \u0e23\u0e32\u0e22\u0e01\u0e32\u0e23 [%s]\n"
        "\u0e25\u0e48\u0e32\u0e2a\u0e38\u0e14: %s\n"
        "\u0e04\u0e34\u0e27\u0e22\u0e31\u0e07\u0e1b\u0e25\u0e2d\u0e14\u0e20\u0e31\u0e22 \u0e40\u0e1b\u0e34\u0e14 /health/%s \u0e40\u0e1e\u0e37\u0e48\u0e2d\u0e14\u0e39\u0e23\u0e32\u0e22\u0e25\u0e30\u0e40\u0e2d\u0e35\u0e22\u0e14"
    ) % (count, config.get("shop_name", "-"), (error_text or "-")[:100], shop_id)

    try:
        line_config = Configuration(access_token=config["line_token"])
        async with AsyncApiClient(line_config) as api_client:
            api = AsyncMessagingApi(api_client)
            for admin_id in config["admin_ids"]:
                await api.push_message(PushMessageRequest(to=admin_id, messages=[TextMessage(text=text)]))
                PUSH_COUNTER[shop_id] = PUSH_COUNTER.get(shop_id, 0) + 1
        PENDING_ALERT_TS[shop_id] = now
        logger.warning("[%s] pending alert sent: %d bookings", shop_id, count)
    except Exception as exc:
        logger.error("[%s] pending alert failed: %r", shop_id, exc)


def _require_admin_key(request: Request) -> None:
    """Reject admin calls unless ADMIN_API_KEY matches. Fails closed when unset."""
    if not ADMIN_API_KEY:
        logger.warning("admin endpoint called but ADMIN_API_KEY is not set")
        raise HTTPException(status_code=403, detail="admin endpoints disabled: set ADMIN_API_KEY")
    provided = request.headers.get("X-Admin-Key", "")
    if not secrets.compare_digest(provided, ADMIN_API_KEY):
        logger.warning("admin endpoint rejected: bad key from %s", request.client.host if request.client else "?")
        raise HTTPException(status_code=401, detail="invalid admin key")


@app.post("/admin/{shop_id}/resync")
async def resync_pending(shop_id: str, request: Request, limit: int = 20):
    _require_admin_key(request)
    try:
        shop_config = get_shop_config(shop_id)
    except HTTPException as exc:
        raise exc

    try:
        rows = db.list_pending(shop_id.lower(), limit=limit)
    except Exception as exc:
        logger.error("[%s] resync: cannot read pending %r", shop_id, exc)
        return JSONResponse(status_code=500, content={"error": "db unavailable"})

    synced = 0
    failed = 0
    details = []
    for row in rows:
        uid = row["booking_uid"]
        try:
            ok = await asyncio.wait_for(
                asyncio.to_thread(
                    save_booking_to_sheets,
                    apps_script_url=shop_config.get("apps_script_url", ""),
                    customer_name=row["customer_name"],
                    phone=row["phone"],
                    service_name=row["service_name"],
                    booking_date=row["booking_date"],
                    booking_time=row["booking_time"],
                    note=row["note"],
                    user_id=row["user_id"],
                    shop_id=row["shop_id"],
                    shop_name=shop_config.get("shop_name", ""),
                    booking_uid=row["booking_uid"],
                ),
                timeout=BOOKING_SAVE_TIMEOUT,
            )
        except Exception as exc:
            ok = False
            details.append({"uid": uid[:8], "error": type(exc).__name__})

        if ok:
            await asyncio.to_thread(db.mark_synced, uid)
            synced += 1
        else:
            await asyncio.to_thread(db.mark_failed, uid, "resync failed")
            failed += 1
            if len(details) < 5:
                details.append({"uid": uid[:8], "error": "save returned false"})

    logger.info("[%s] resync done: %d synced, %d failed", shop_id, synced, failed)
    return {
        "shop_id": shop_id.lower(),
        "attempted": len(rows),
        "synced": synced,
        "failed": failed,
        "remaining": db.pending_count(shop_id.lower()),
        "details": details,
    }


CSV_BOOKING_FIELDS = (
    "booking_date",
    "booking_time",
    "customer_name",
    "phone",
    "service_name",
    "status",
    "note",
)


@app.get("/admin/{shop_id}/bookings")
async def admin_bookings(
    shop_id: str,
    request: Request,
    include_cancelled: bool = False,
    limit: int = 200,
):
    _require_admin_key(request)
    rows = await asyncio.to_thread(
        db.list_bookings, shop_id, include_cancelled, limit
    )
    return {"shop_id": shop_id.lower(), "count": len(rows), "bookings": rows}


@app.get("/admin/{shop_id}/bookings.csv")
async def admin_bookings_csv(
    shop_id: str,
    request: Request,
    include_cancelled: bool = False,
    limit: int = 200,
):
    _require_admin_key(request)
    rows = await asyncio.to_thread(
        db.list_bookings, shop_id, include_cancelled, limit
    )
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=CSV_BOOKING_FIELDS, extrasaction="ignore")
    writer.writeheader()
    for row in rows:
        writer.writerow({name: row.get(name, "") for name in CSV_BOOKING_FIELDS})
    return Response(
        content="\ufeff" + buffer.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": 'attachment; filename="%s-bookings.csv"' % shop_id.lower()
        },
    )


@app.get("/health/{shop_id}")
async def shop_health(shop_id: str, ping: bool = False):
    info = inspect_shop_env(shop_id)
    try:
        pending_sync = db.pending_count(shop_id)
    except Exception:
        pending_sync = -1
    try:
        shadow_on = 1 if ai_agent._shadow_commits_enabled() else 0
        shadow_ok = int(ai_agent._SHADOW_COMMITS_COUNTER.get("ok", 0))
        shadow_err = int(ai_agent._SHADOW_COMMITS_COUNTER.get("error", 0))
    except Exception:
        shadow_on, shadow_ok, shadow_err = -1, -1, -1
    try:
        commits_total = db.commit_count()
    except Exception:
        commits_total = -1
    result = {
        "shop_id": shop_id.lower(),
        "env_prefix": info["prefix"],
        "env_prefixes_found": info["raw_prefixes"],
        "fields": info["fields"],
        "env_sources": info.get("sources", {}),
        "warnings": list(info["warnings"]),
        "push_sent": PUSH_COUNTER.get(shop_id.lower(), 0),
        "pending_sync": pending_sync,
        "shadow_commits_enabled": shadow_on,
        "shadow_commits_ok": shadow_ok,
        "shadow_commits_error": shadow_err,
        "commits_total": commits_total,
        "admin_auth": "enabled" if ADMIN_API_KEY else "disabled",
        "configured": False,
    }

    shop_config = None
    try:
        shop_config = get_shop_config(shop_id)
    except HTTPException as exc:
        result["error"] = exc.detail
    except Exception as exc:
        result["error"] = type(exc).__name__

    if shop_config:
        result["configured"] = True
        result["shop_name"] = shop_config["shop_name"]
        result["enable_sheets"] = shop_config["enable_sheets"]
        result["enable_booking"] = shop_config["enable_booking"]
        result["admin_count"] = len(shop_config["admin_ids"])
        result["providers"] = {
            "openai": "SET" if shop_config["openai_api_key"] else "MISSING",
            "groq": "SET" if shop_config["groq_api_key"] else "MISSING",
            "gemini": "SET" if shop_config["ai_api_key"] else "MISSING",
        }
        if not any(v == "SET" for v in result["providers"].values()):
            result["warnings"].append("no AI provider key set; replies will fail")

        if ping and shop_config["apps_script_url"]:
            from sheets_service import get_shop_knowledge

            started = time.time()
            try:
                text = await asyncio.wait_for(
                    get_shop_knowledge(shop_id.lower(), shop_config["apps_script_url"], raise_on_error=True),
                    timeout=8.0,
                )
                result["sheets_ping"] = {
                    "ok": bool(text),
                    "chars": len(text),
                    "ms": int((time.time() - started) * 1000),
                }
                if not text:
                    result["warnings"].append("Apps Script reachable but returned empty knowledge")
            except Exception as exc:
                detail = str(exc).strip() or repr(exc)
                result["sheets_ping"] = {
                    "ok": False,
                    "error": type(exc).__name__,
                    "detail": detail[:200],
                    "ms": int((time.time() - started) * 1000),
                }
                result["warnings"].append("Apps Script unreachable: " + type(exc).__name__)
        elif ping:
            result["warnings"].append("ping requested but APPS_SCRIPT_URL is not set")

    return result


@app.on_event("startup")
async def log_shops_on_startup():
    shops = discover_shop_ids()
    logger.info("=" * 64)
    logger.info("shop prefixes detected: %d" % len(shops))
    for prefix in sorted(shops):
        info = inspect_shop_env(prefix)
        token_ok = info["fields"]["LINE_CHANNEL_ACCESS_TOKEN"] != "MISSING" or info["fields"]["LINE_TOKEN"] != "MISSING"
        log_fn = logger.info if token_ok else logger.warning
        log_fn("  %-18s %-10s %d env vars" % (prefix, "OK" if token_ok else "INCOMPLETE", len(shops[prefix])))
        for warning in info["warnings"]:
            logger.warning("      warning: %s" % warning)
    if not shops:
        logger.info("  none. add <SHOP>_LINE_CHANNEL_ACCESS_TOKEN and <SHOP>_LINE_CHANNEL_SECRET")

    import os as _os

    reserved = [k for k in ("DEFAULT", "GLOBAL") if any(v.startswith(k + "_") for v in _os.environ)]
    if reserved:
        logger.info("  reserved prefixes present: %s (callable via /bot/<name>/webhook)", ", ".join(reserved))
    logger.info("=" * 64)

    try:
        _shadow_on = 1 if ai_agent._shadow_commits_enabled() else 0
    except Exception as exc:
        _shadow_on = -1
        logger.error("shadow flag read failed: %r", exc)
    logger.info("shadow commits enabled=%s (env SHADOW_COMMITS)", _shadow_on)
    try:
        logger.info("appointment_commits rows: %d", db.commit_count())
    except Exception as exc:
        logger.error("commit count failed: %r", exc)

    try:
        removed = db.prune_state()
        logger.info("state pruned: %d stale rows", removed)
    except Exception as exc:
        logger.error("state prune failed: %r", exc)


@app.post("/bot/{shop_id}/webhook")
async def line_webhook(shop_id: str, request: Request):
    config = get_shop_config(shop_id)
    signature = request.headers.get("X-Line-Signature", "")
    body = await request.body()
    body_text = body.decode("utf-8")

    parser = WebhookParser(config["line_secret"])
    try:
        events = parser.parse(body_text, signature)
    except InvalidSignatureError:
        raise HTTPException(status_code=400, detail="Invalid signature")

    line_config = Configuration(access_token=config["line_token"])

    async with AsyncApiClient(line_config) as api_client:
        line_bot_api = AsyncMessagingApi(api_client)

        for event in events:
            if not isinstance(event, MessageEvent) or not isinstance(event.message, TextMessageContent):
                continue

            user_id = event.source.user_id
            user_text = event.message.text.strip()


            # คำสั่งเช็ก User ID สำหรับเจ้าของร้าน
            if user_text.lower() == "/myid":
                await line_bot_api.reply_message(
                    ReplyMessageRequest(
                        reply_token=event.reply_token,
                        messages=[TextMessage(text=f"รหัสรับการแจ้งเตือน (User ID) ของคุณคือ:\n{user_id}\n\n(คัดลอกรหัสนี้ส่งให้ผู้ดูแลระบบเพื่อเปิดรับการแจ้งเตือนได้เลยครับ)")]
                    )
                )
                continue

            # Admin only: /refresh clears knowledge cache so sheet edits show up instantly
            if user_text in ("/refresh", "/reload") and user_id in config["admin_ids"]:
                cleared = clear_knowledge_cache(config["shop_id"])
                await line_bot_api.reply_message(
                    ReplyMessageRequest(
                        reply_token=event.reply_token,
                        messages=[TextMessage(text=f"🔄 ล้างแคชข้อมูลร้านแล้ว {cleared} รายการ\nข้อความถัดไปจะดึงข้อมูลใหม่จาก Google Sheets ครับ")]
                    )
                )
                continue

            now_ts = time.time()
            _prune_rate_buckets(now_ts)
            allowed_user, retry_after = _rate_allow(_USER_HITS, f"{config['shop_id']}|{user_id}", RATE_USER_PER_MIN, now_ts)
            allowed_shop, retry_after_shop = _rate_allow(_SHOP_HITS, config["shop_id"], RATE_SHOP_PER_MIN, now_ts)
            if not allowed_user or not allowed_shop:
                wait_s = max(retry_after, retry_after_shop)
                logger.warning(
                    "[%s] rate limited user=%s user_ok=%s shop_ok=%s",
                    config["shop_id"], user_id, allowed_user, allowed_shop,
                )
                if _should_notify_rate(config["shop_id"], user_id, now_ts):
                    try:
                        await line_bot_api.reply_message(
                            ReplyMessageRequest(
                                reply_token=event.reply_token,
                                messages=[TextMessage(text=_MSG_RATE_LIMITED)],
                            )
                        )
                    except Exception as exc:
                        logger.warning("[%s] rate-limit notice failed: %r", config["shop_id"], exc)
                continue
            # ประมวลผลคำตอบด้วย AI
            reply_text, booking_alert, handover_alert = await ask_shop_ai(config, user_id, user_text)

            await line_bot_api.reply_message(
                ReplyMessageRequest(
                    reply_token=event.reply_token,
                    messages=[TextMessage(text=reply_text.strip())]
                )
            )

            # แจ้งเตือนแอดมินเมื่อมีการจองคิวใหม่
            if booking_alert and config["admin_ids"]:
                if isinstance(booking_alert, tuple):
                    alert_msg, pending_error = booking_alert
                else:
                    alert_msg, pending_error = booking_alert, None
                for admin_id in config["admin_ids"]:
                    try:
                        await line_bot_api.push_message(
                            PushMessageRequest(to=admin_id, messages=[TextMessage(text=alert_msg)])
                        )
                        PUSH_COUNTER[config["shop_id"]] = PUSH_COUNTER.get(config["shop_id"], 0) + 1
                    except Exception as e:
                        logger.warning(f"Push booking alert failed: {e}")
                if pending_error:
                    await _maybe_alert_pending(config, pending_error)

            # แจ้งเตือนแอดมินเมื่อบอทส่งต่อเคส
            if handover_alert and config["admin_ids"]:
                handover_msg = (
                    f"🙋‍♂️ [{config['shop_name']}] ลูกค้าขอติดต่อเจ้าหน้าที่\n"
                    f"ข้อความล่าสุด: \"{user_text}\"\n"
                    f"กรุณาเข้าตอบแชตลูกค้าใน LINE OA ครับ"
                )
                _alert_detail = str(handover_alert or "").strip()
                if _alert_detail:
                    handover_msg = handover_msg + "\n\n" + _alert_detail
                for admin_id in config["admin_ids"]:
                    try:
                        await line_bot_api.push_message(
                            PushMessageRequest(to=admin_id, messages=[TextMessage(text=handover_msg)])
                        )
                        PUSH_COUNTER[config["shop_id"]] = PUSH_COUNTER.get(config["shop_id"], 0) + 1
                    except Exception as e:
                        logger.warning(f"Push handover alert failed: {e}")

    return "OK"