import os
import re
import time
import json
import httpx
import asyncio
import logging
from datetime import datetime, timezone, timedelta
from google import genai
from google.genai import types
import db
from sheets_service import get_shop_knowledge, save_booking_to_sheets, cancel_booking_in_sheets

logger = logging.getLogger(__name__)

# เก็บประวัติแชท (จำ 8 ข้อความล่าสุด), คิวรอยืนยัน และ Cache ข้อมูลร้านใน RAM
CHAT_HISTORIES = db.SqliteDict("chat_history")
PENDING_BOOKINGS = db.SqliteDict("pending_booking")
SLOT_BLOCKED = db.SqliteDict("slot_blocked")
CUSTOMER_PROFILES = db.SqliteDict("customer_profile")
KNOWLEDGE_CACHE: dict[str, tuple[float, str]] = {}
CACHE_TTL_SECONDS = int(os.getenv("KNOWLEDGE_CACHE_TTL", "60"))  # seconds; 0 = always fresh

GROQ_PRIMARY_MODELS = [
    "openai/gpt-oss-120b",
]

PROVIDER_ORDER = [
    p.strip().lower()
    for p in os.getenv("AI_PROVIDER_ORDER", "groq,gemini").split(",")
    if p.strip()
]

THAI_TZ = timezone(timedelta(hours=7))
THAI_DAYS = ["จันทร์", "อังคาร", "พุธ", "พฤหัสบดี", "ศุกร์", "เสาร์", "อาทิตย์"]
THAI_MONTHS = [
    "", "มกราคม", "กุมภาพันธ์", "มีนาคม", "เมษายน", "พฤษภาคม", "มิถุนายน",
    "กรกฎาคม", "สิงหาคม", "กันยายน", "ตุลาคม", "พฤศจิกายน", "ธันวาคม"
]


def _get_thai_now_text() -> str:
    now = datetime.now(THAI_TZ)
    day_name = THAI_DAYS[now.weekday()]
    month_name = THAI_MONTHS[now.month]
    be_year = now.year + 543
    return f"วัน{day_name}ที่ {now.day} {month_name} พ.ศ. {be_year} (ค.ศ. {now.year}) เวลา {now.strftime('%H:%M')} น."


async def _get_cached_knowledge(shop_id: str, apps_script_url: str) -> str:
    cache_key = f"{shop_id}|{apps_script_url}"
    now = time.time()
    cached = KNOWLEDGE_CACHE.get(cache_key)
    if cached and cached[0] > now:
        return cached[1]
    try:
        fresh_text = await asyncio.wait_for(
            get_shop_knowledge(shop_id, apps_script_url),
            timeout=6.0
        )
        if fresh_text:
            KNOWLEDGE_CACHE[cache_key] = (now + CACHE_TTL_SECONDS, fresh_text)
            return fresh_text
    except Exception as e:
        logger.warning(f"[{shop_id}] Sheets fetch timeout/error: {e}")
    # return stale value but do NOT extend its TTL
    return cached[1] if cached else ""


def clear_knowledge_cache(shop_id: str) -> int:
    targets = [k for k in KNOWLEDGE_CACHE if k.split("|")[0] == shop_id]
    for k in targets:
        KNOWLEDGE_CACHE.pop(k, None)
    return len(targets)



def _env_bool(name: str, default: bool = False) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in ("true", "1", "yes", "on")


BOOKING_DATE_GUARD = _env_bool("BOOKING_DATE_GUARD", True)
BOOKING_MAX_DAYS_AHEAD = int(os.getenv("BOOKING_MAX_DAYS_AHEAD", "365"))

_MSG_BAD_DATE_CUSTOMER = "ขออภัยค่ะ ระบบอ่านวันที่ที่แจ้งได้เป็น \"%(date)s\" ซึ่งไม่ถูกต้องหรือเป็นวันที่ผ่านมาแล้ว 🙏\nวันนี้คือ %(today)s กรุณาแจ้งวันที่ต้องการจองใหม่ แล้วพิมพ์ \"ยืนยัน\" อีกครั้งนะคะ"
_MSG_BAD_DATE_FAR = 'ขออภัยค่ะ ระบบรับจองล่วงหน้าได้ไม่เกิน 1 ปี จึงยังรับวันที่ %(date)s ไม่ได้ 🙏\nวันนี้คือ %(today)s กรุณาเลือกวันที่ใกล้กว่านี้ แล้วพิมพ์ "ยืนยัน" อีกครั้งนะคะ'
_MSG_BAD_DATE_UNREADABLE = 'ขออภัยค่ะ ระบบอ่านวันที่ "%(date)s" ไม่ออก 🙏\nวันนี้คือ %(today)s กรุณาแจ้งเป็น วัน เดือน ปี เช่น 5 ธันวาคม 2569 แล้วพิมพ์ "ยืนยัน" อีกครั้งนะคะ'
_MSG_SLOT_TAKEN_CUSTOMER = 'ขออภัยค่ะ ช่วงเวลา %(date)s เวลา %(time)s มีลูกค้าจองไว้แล้ว 🙏\nกรุณาแจ้งวันและเวลาอื่นที่สะดวก แล้วพิมพ์ "ยืนยัน" อีกครั้งนะคะ'
_MSG_SLOT_TAKEN_ADMIN = '⚠️ ไม่ได้บันทึกคิว เพราะช่วงเวลานี้ถูกจองแล้ว [%(shop)s]\n%(summary)s\nกรุณาติดต่อลูกค้าเพื่อเลื่อนนัดครับ'
_MSG_BAD_TIME_CUSTOMER = 'ขออภัยค่ะ ระบบอ่านเวลาที่แจ้งได้เป็น "%(time)s" ไม่ออก 🙏\nกรุณาแจ้งเวลาเป็น ชั่วโมง เช่น 14:00 แล้วพิมพ์ "ยืนยัน" อีกครั้งนะคะ'
_MSG_BAD_DATE_ADMIN = "⚠️ ไม่ได้บันทึกคิว เพราะวันที่ไม่ผ่านการตรวจสอบ [%(shop)s]\n%(summary)s\nวันที่ที่ได้รับ: %(date)s\nกรุณาติดต่อลูกค้าเพื่อยืนยันวันนัดด้วยครับ"

_DATE_RULE = (
    "- วันที่ในแท็ก booking_date ต้องเป็นรูปแบบ YYYY-MM-DD และเป็นปี ค.ศ. เท่านั้น (ถ้าลูกค้าพิมพ์ปี พ.ศ. หรือชื่อเดือน ให้แปลงเป็น ค.ศ. ก่อน)\n"
    "- ตัวอย่างการแปลง: 5 ธันวาคม 2569 -> 2026-12-05 , 5 ธ.ค. 69 -> 2026-12-05 , 12/05/2569 -> 2026-05-12\n"
    "- ก่อนแนบแท็ก ให้ตรวจสอบว่า วันที่ในแท็กเป็นวันเดียวกับที่ทวนให้ลูกค้าเห็นในข้อความเดียวกัน และต้องไม่เป็นวันที่ผ่านมาแล้ว ถ้าผ่านมาแล้วให้ถามวันใหม่\n"
    "- หากลูกค้าพิมพ์วันแบบสัมพัทธ์ (เช่น พรุ่งนี้ มะรืนนี้ เสาร์หน้า อาทิตย์นี้) ให้คำนวณเป็นวันที่จริงจากเวลาปัจจุบันก่อน แล้วจึงใส่ในแท็ก\n"
)

_DATE_RULE = _DATE_RULE + (
    "\u0e2b\u0e49\u0e32\u0e21\u0e1e\u0e34\u0e21\u0e1e\u0e4c\u0e27\u0e31\u0e19\u0e17\u0e35\u0e48\u0e41\u0e1a\u0e1a \u0e04.\u0e28. \u0e40\u0e0a\u0e48\u0e19 2026-12-05 \u0e43\u0e19\u0e02\u0e49\u0e2d\u0e04\u0e27\u0e32\u0e21\u0e17\u0e35\u0e48\u0e25\u0e39\u0e01\u0e04\u0e49\u0e32\u0e2d\u0e48\u0e32\u0e19 \u0e43\u0e2b\u0e49\u0e43\u0e0a\u0e49\u0e20\u0e32\u0e29\u0e32\u0e44\u0e17\u0e22\u0e41\u0e1a\u0e1a \u0e1e.\u0e28. \u0e40\u0e0a\u0e48\u0e19 5 \u0e18\u0e31\u0e19\u0e27\u0e32\u0e04\u0e21 \u0e1e.\u0e28. 2569 \u0e40\u0e2a\u0e21\u0e2d (\u0e43\u0e19\u0e41\u0e17\u0e47\u0e01\u0e22\u0e31\u0e07\u0e43\u0e0a\u0e49 YYYY-MM-DD \u0e04.\u0e28. \u0e15\u0e32\u0e21\u0e40\u0e14\u0e34\u0e21)\n"
    "\u0e40\u0e21\u0e37\u0e48\u0e2d\u0e17\u0e27\u0e19\u0e19\u0e31\u0e14 \u0e43\u0e2b\u0e49\u0e23\u0e30\u0e1a\u0e38\u0e27\u0e31\u0e19\u0e43\u0e19\u0e2a\u0e31\u0e1b\u0e14\u0e32\u0e2b\u0e4c\u0e14\u0e49\u0e27\u0e22 \u0e40\u0e0a\u0e48\u0e19 \u0e27\u0e31\u0e19\u0e40\u0e2a\u0e32\u0e23\u0e4c\u0e17\u0e35\u0e48 5 \u0e18\u0e31\u0e19\u0e27\u0e32\u0e04\u0e21 \u0e1e.\u0e28. 2569 \u0e41\u0e25\u0e30\u0e15\u0e49\u0e2d\u0e07\u0e15\u0e23\u0e07\u0e01\u0e31\u0e1a\u0e27\u0e31\u0e19\u0e17\u0e35\u0e48\u0e25\u0e39\u0e01\u0e04\u0e49\u0e32\u0e1e\u0e34\u0e21\u0e1e\u0e4c\u0e21\u0e32\u0e17\u0e38\u0e01\u0e04\u0e23\u0e31\u0e49\u0e07 \u0e16\u0e49\u0e32\u0e44\u0e21\u0e48\u0e41\u0e19\u0e48\u0e43\u0e08\u0e43\u0e2b\u0e49\u0e16\u0e32\u0e21\u0e22\u0e37\u0e19\u0e22\u0e31\u0e19\u0e01\u0e48\u0e2d\u0e19\n"
)

_THAI_DATE_DISPLAY = "%d %s \u0e1e.\u0e28. %d"
_DASH_CHARS = "\u2010\u2011\u2012\u2013\u2014\u2015\u2212"
_DASH_TABLE = {ord(_ch): "-" for _ch in _DASH_CHARS}
_ISO_DATE_IN_TEXT = re.compile("[0-9]{4}[" + _DASH_CHARS + r"\-/.]{1}[0-9]{1,2}[" + _DASH_CHARS + r"\-/.]{1}[0-9]{1,2}")
_PHONE_LIKE = re.compile(r"0\d[^0-9]{0,2}\d{3}[^0-9]{0,2}\d{3,4}")
# Phone-like token without joining digits across words. Unlike _phone_digits it
# does not strip every non-digit first, so list numbers, dates and times cannot
# add up to a fake phone. Separators may be a space or a dash (incl. U+2011).
_PHONE_SEP = r"[\s\u2010\u2011\u2012\u2013\u2014\u2015\u2212-]{0,2}"
_PHONE_IN_TEXT = re.compile(r"0\d{2}" + _PHONE_SEP + r"\d{3}" + _PHONE_SEP + r"\d{3,4}")


def _normalize_dashes(text: str) -> str:
    return (text or "").translate(_DASH_TABLE)


def _thai_date_display(value) -> str:
    if not value:
        return "-"
    if hasattr(value, "year") and hasattr(value, "month") and hasattr(value, "day"):
        parsed = value
    else:
        parsed = _parse_booking_date(str(value))
    if not parsed:
        return str(value)
    return _THAI_DATE_DISPLAY % (parsed.day, THAI_MONTHS[parsed.month], parsed.year + 543)


def _thai_dates_in_text(text: str) -> str:
    if not text:
        return text

    def _repl(match):
        raw = _normalize_dashes(match.group(0)).replace("/", "-").replace(".", "-")
        parsed = _parse_booking_date(raw)
        return _thai_date_display(parsed) if parsed else match.group(0)

    return _ISO_DATE_IN_TEXT.sub(_repl, text)


def _extract_draft_json(text: str):
    if not text:
        return None
    idx = text.find("BOOKING_DRAFT")
    if idx < 0:
        return None
    start = text.find("{", idx)
    if start < 0:
        return None
    depth = 0
    in_str = False
    escaped = False
    for pos in range(start, len(text)):
        ch = text[pos]
        if in_str:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[start:pos + 1]
    return None


def _draft_from_text(text: str):
    raw = _extract_draft_json(text)
    if not raw:
        return None
    try:
        parsed = json.loads(raw)
    except Exception:
        return None
    return parsed if isinstance(parsed, dict) else None


def _find_tag_span(text: str, idx: int):
    open_at = text.rfind("[", 0, idx)
    if open_at < 0:
        return None
    json_text = _extract_draft_json(text)
    if json_text:
        brace_at = text.find(json_text, idx)
        if brace_at >= 0:
            pos = brace_at + len(json_text)
            while pos < len(text) and text[pos] in " \t\r\n":
                pos += 1
            if pos < len(text) and text[pos] == "]":
                return open_at, pos + 1
            return open_at, pos
    close_at = text.find("]", idx)
    if close_at >= 0:
        return open_at, close_at + 1
    return open_at, len(text)


def _strip_draft_tag(text: str) -> str:
    out = text or ""
    while True:
        idx = out.find("BOOKING_DRAFT")
        if idx < 0:
            return out
        span = _find_tag_span(out, idx)
        if span is None:
            return out.replace("BOOKING_DRAFT", "")
        start, end = span
        out = out[:start] + out[end:]


_WEEKDAY_PREFIX = "(?:\u0e27\u0e31\u0e19)?"
_WEEKDAY_SUFFIX = "(?:\u0e17\u0e35\u0e48)?"
_THAI_MONTH_ALT = "|".join(THAI_MONTHS[1:])
_THAI_DATE_TEXT_RE = re.compile("([0-9]{1,2})\\s*(" + _THAI_MONTH_ALT + ")\\s*(?:\u0e1e.\u0e28.\\s*)?([0-9]{4})")
_WEEKDAY_IN_TEXT_RE = re.compile(_WEEKDAY_PREFIX + "(" + "|".join(THAI_DAYS) + ")" + _WEEKDAY_SUFFIX)


def _phone_digits(text: str) -> bool:
    digits = re.sub(r"[^0-9]", "", (text or "").translate(_THAI_DIGIT_TABLE))
    return re.search(r"0[0-9]{8,9}", digits) is not None


def _date_spans(text: str):
    spans = []
    for match in _THAI_DATE_TEXT_RE.finditer(text or ""):
        parsed = _recap_date(match.group(0))
        if parsed:
            spans.append((match.start(), match.end(), THAI_DAYS[parsed.weekday()]))
    for match in _ISO_DATE_IN_TEXT.finditer(text or ""):
        raw = _normalize_dashes(match.group(0)).replace("/", "-").replace(".", "-")
        parsed = _parse_booking_date(raw)
        if parsed:
            spans.append((match.start(), match.end(), THAI_DAYS[parsed.weekday()]))
    return spans


_RELATIVE_DAY_WORDS = (
    ("มะรืนนี้", 2),
    ("มะรืน", 2),
    ("พรุ่งนี้", 1),
    ("วันนี้", 0),
    ("เมื่อวานนี้", -1),
    ("เมื่อวาน", -1),
)
_RELATIVE_DAY_GAP_MAX = 12


def _date_spans_with_dates(text: str):
    spans = []
    for match in _THAI_DATE_TEXT_RE.finditer(text or ""):
        parsed = _recap_date(match.group(0))
        if parsed:
            spans.append((match.start(), match.end(), parsed))
    for match in _ISO_DATE_IN_TEXT.finditer(text or ""):
        raw = _normalize_dashes(match.group(0)).replace("/", "-").replace(".", "-")
        parsed = _parse_booking_date(raw)
        if parsed:
            spans.append((match.start(), match.end(), parsed))
    return sorted(spans, key=lambda item: item[0])


def _fix_relative_day_in_text(text: str) -> tuple:
    """Make today/tomorrow/day-after agree with THAI_TZ.

    The model has no clock of its own. When a reply puts a date right after a
    relative day word, that date has to be the real one, so recompute it here
    instead of trusting the reply. Returns (new_text, fixes).
    """
    if not text:
        return text, []
    today = datetime.now(THAI_TZ).date()
    fixes = []
    out = text
    for word, offset in _RELATIVE_DAY_WORDS:
        expected = today + timedelta(days=offset)
        search_from = 0
        while True:
            idx = out.find(word, search_from)
            if idx < 0:
                break
            word_end = idx + len(word)
            search_from = word_end
            hit = None
            for start, end, parsed in _date_spans_with_dates(out):
                if start < word_end:
                    continue
                gap = out[word_end:start]
                if not re.search(r"[0-9]", gap) and len(gap) <= _RELATIVE_DAY_GAP_MAX:
                    hit = (start, end, parsed)
                break
            if not hit:
                continue
            start, end, parsed = hit
            if parsed == expected:
                continue
            replacement = _thai_date_display(expected)
            fixes.append((word, parsed.isoformat(), expected.isoformat()))
            out = out[:start] + replacement + out[end:]
            search_from = start + len(replacement)
    return out, fixes


def _fix_weekday_in_text(text: str) -> str:
    if not text:
        return text
    spans = _date_spans(text)
    if not spans:
        return text
    out = text
    for start, end, correct in sorted(spans, key=lambda item: item[0], reverse=True):
        lo = max(0, start - 40)
        hi = min(len(out), end + 24)
        window = out[lo:hi]

        def _keep_prefix(match, correct=correct):
            return match.group(0).replace(match.group(1), correct)

        out = out[:lo] + _WEEKDAY_IN_TEXT_RE.sub(_keep_prefix, window) + out[hi:]
    return out



CUSTOMER_MEMORY_DAYS = int(os.getenv("CUSTOMER_MEMORY_DAYS", "7"))
CUSTOMER_MEMORY_MAX_DAYS = int(os.getenv("CUSTOMER_MEMORY_MAX_DAYS", "365"))
_MEM_HEAD = "=== \u0e02\u0e49\u0e2d\u0e21\u0e39\u0e25\u0e25\u0e39\u0e01\u0e04\u0e49\u0e32\u0e17\u0e35\u0e48\u0e08\u0e33\u0e44\u0e27\u0e49 ==="
_MEM_NAME = "\u0e0a\u0e37\u0e48\u0e2d: "
_MEM_PHONE = "\u0e40\u0e1a\u0e2d\u0e23\u0e4c\u0e42\u0e17\u0e23: "
_MEM_SERVICE = "\u0e1a\u0e23\u0e34\u0e01\u0e32\u0e23\u0e25\u0e48\u0e32\u0e2a\u0e38\u0e14: "
_MEM_LAST = "\u0e19\u0e31\u0e14\u0e25\u0e48\u0e32\u0e2a\u0e38\u0e14: "
_MEM_RULE = "- \u0e43\u0e0a\u0e49\u0e02\u0e49\u0e2d\u0e21\u0e39\u0e25\u0e19\u0e35\u0e49\u0e17\u0e31\u0e01\u0e17\u0e32\u0e22\u0e41\u0e25\u0e30\u0e2b\u0e49\u0e32\u0e21\u0e16\u0e32\u0e21\u0e0b\u0e49\u0e33 \u0e16\u0e49\u0e32\u0e08\u0e30\u0e08\u0e2d\u0e07\u0e04\u0e34\u0e27\u0e43\u0e2b\u0e21\u0e48\u0e43\u0e2b\u0e49\u0e17\u0e27\u0e19\u0e02\u0e49\u0e2d\u0e21\u0e39\u0e25\u0e01\u0e31\u0e1a\u0e25\u0e39\u0e01\u0e04\u0e49\u0e32\u0e2d\u0e35\u0e01\u0e04\u0e23\u0e31\u0e49\u0e07\u0e01\u0e48\u0e2d\u0e19\u0e1a\u0e31\u0e19\u0e17\u0e36\u0e01"


def _utc_stamp(delta_days: int = 0) -> str:
    return (datetime.now(timezone.utc) + timedelta(days=delta_days)).isoformat(timespec="seconds")


def _profile_key(shop_id: str, user_id: str) -> tuple:
    return (shop_id, user_id)


def _load_profile(shop_id: str, user_id: str):
    try:
        profile = CUSTOMER_PROFILES.get(_profile_key(shop_id, user_id))
    except Exception as err:
        logger.error("profile read failed: %r", err)
        return None
    if not isinstance(profile, dict) or not profile:
        return None
    if str(profile.get("expires_at") or "") < _utc_stamp():
        return None
    return profile


def _remember_customer(shop_id: str, user_id: str, booking=None) -> None:
    key = _profile_key(shop_id, user_id)
    profile = _load_profile(shop_id, user_id) or {}
    profile["last_seen"] = _utc_stamp()
    if isinstance(booking, dict):
        for src, dst in (("customer_name", "customer_name"), ("phone", "phone"), ("service_name", "service_name")):
            value = str(booking.get(src) or "").strip()
            if value:
                profile[dst] = value
    candidate = max(_utc_stamp(CUSTOMER_MEMORY_DAYS), str(profile.get("expires_at") or ""))
    if isinstance(booking, dict):
        parsed = _parse_booking_date(str(booking.get("booking_date") or ""))
        if parsed:
            profile["last_booking_date"] = parsed.isoformat()
            booked_end = datetime(parsed.year, parsed.month, parsed.day, tzinfo=timezone.utc).isoformat(timespec="seconds")
            candidate = max(candidate, booked_end)
            logger.info("customer memory extended to %s for %s", parsed.isoformat(), "|".join(str(p) for p in key))
    profile["expires_at"] = min(candidate, _utc_stamp(CUSTOMER_MEMORY_MAX_DAYS))
    try:
        CUSTOMER_PROFILES[key] = profile
    except Exception as err:
        logger.error("profile write failed: %r", err)


def _customer_memory_note(shop_id: str, user_id: str) -> str:
    profile = _load_profile(shop_id, user_id)
    if not profile:
        return ""
    lines = [_MEM_HEAD]
    if profile.get("customer_name"):
        lines.append(_MEM_NAME + str(profile["customer_name"]))
    if profile.get("phone"):
        lines.append(_MEM_PHONE + str(profile["phone"]))
    if profile.get("service_name"):
        lines.append(_MEM_SERVICE + str(profile["service_name"]))
    if profile.get("last_booking_date"):
        lines.append(_MEM_LAST + _thai_date_display(profile["last_booking_date"]))
    if len(lines) == 1:
        return ""
    lines.append(_MEM_RULE)
    return "\n".join(lines)



_RECAP_NAME = "\u0e0a\u0e37\u0e48\u0e2d"
_RECAP_PHONE = "\u0e40\u0e1a\u0e2d\u0e23\u0e4c\u0e42\u0e17\u0e23"
_RECAP_SERVICE = "\u0e1a\u0e23\u0e34\u0e01\u0e32\u0e23"
_RECAP_DATE = "\u0e27\u0e31\u0e19\u0e17\u0e35\u0e48"
_RECAP_TIME = "\u0e40\u0e27\u0e25\u0e32"
_BE_LABEL = "\u0e1e.\u0e28."
_CE_LABEL = "\u0e04.\u0e28."
_THAI_MONTH_ALT = "|".join(THAI_MONTHS[1:])
_RECAP_MONTH_RE = re.compile("([0-9]{1,2})\\s*(" + _THAI_MONTH_ALT + ")\\s*(?:\\u0e1e\\.\\u0e28\\.\\s*)?([0-9]{2,4})")
_RECAP_ISO_RE = re.compile("([0-9]{4})[-\\u2010-\\u2015/.]([0-9]{1,2})[-\\u2010-\\u2015/.]([0-9]{1,2})")
_RECAP_DIGITS_RE = re.compile(r"0[0-9]{8,9}")


def _label_tail(text: str, label: str) -> str:
    for line in (text or "").splitlines():
        idx = line.find(label)
        if idx >= 0:
            return line[idx + len(label):]
    return ""


def _digits_only(text: str) -> str:
    return re.sub(r"[^0-9]", "", (text or "").translate(_THAI_DIGIT_TABLE))


def _recap_phone(*texts) -> str:
    for text in texts:
        for chunk in (_label_tail(text, _RECAP_PHONE), text):
            found = _RECAP_DIGITS_RE.search(_digits_only(chunk))
            if found:
                return found.group(0)
    return ""


def _recap_service(text: str) -> str:
    tail = _label_tail(text, _RECAP_SERVICE).strip(" \t:-\u2013\u2014")
    return tail[:80]


def _recap_time(*texts) -> str:
    for text in texts:
        for chunk in (_label_tail(text, _RECAP_TIME), text):
            found = re.search("([0-9]{1,2})\\s*[:.]\\s*([0-9]{2})", chunk or "")
            if found:
                normalized = _parse_booking_time(found.group(0))
                if normalized:
                    return normalized
    return ""


def _recap_date(*texts):
    for text in texts:
        for chunk in (_label_tail(text, _RECAP_DATE), text):
            cleaned = (chunk or "").replace(_BE_LABEL, " ").replace(_CE_LABEL, " ")
            parsed = _parse_booking_date(cleaned)
            if parsed:
                return parsed
            found = _RECAP_MONTH_RE.search(cleaned)
            if found:
                month_name = found.group(2)
                if month_name in THAI_MONTHS:
                    parsed = _safe_date(_fix_year(int(found.group(3))), THAI_MONTHS.index(month_name), int(found.group(1)))
                    if parsed:
                        return parsed
            found = _RECAP_ISO_RE.search(cleaned)
            if found:
                parsed = _safe_date(_fix_year(int(found.group(1))), int(found.group(2)), int(found.group(3)))
                if parsed:
                    return parsed
    return None


def _recap_name(customer_text: str, model_text: str) -> str:
    for text in (customer_text, model_text):
        tail = _label_tail(text, _RECAP_NAME)
        if not tail:
            continue
        tail = re.split(r"[0-9\n]", tail)[0]
        tail = tail.strip(" \t:-\u2013\u2014")
        tail = re.sub(r"\s+", " ", tail)
        if len(tail) >= 2:
            return tail[:60]
    return ""


def _draft_from_recap(model_text: str, customer_text: str):
    name = _recap_name(customer_text, model_text)
    phone = _recap_phone(model_text, customer_text)
    parsed_date = _recap_date(model_text, customer_text)
    booking_time = _recap_time(model_text, customer_text)
    service = _recap_service(model_text) or "-"
    if not name or not phone or not parsed_date or not booking_time:
        logger.warning(
            "recap draft incomplete name=%s phone=%s date=%s time=%s",
            bool(name), bool(phone), bool(parsed_date), bool(booking_time),
        )
        return None
    return {
        "customer_name": name,
        "phone": phone,
        "service_name": service,
        "booking_date": parsed_date.isoformat(),
        "booking_time": booking_time,
        "note": "-",
    }


def _recent_user_text(session_key) -> str:
    try:
        history = CHAT_HISTORIES.get(session_key, [])
    except Exception:
        return ""
    parts = [entry.get("text") or "" for entry in (history or []) if entry.get("role") == "user"]
    return "\n".join(reversed(parts))



def _last_user_text(session_key) -> str:
    try:
        history = CHAT_HISTORIES.get(session_key, [])
    except Exception:
        return ""
    for entry in reversed(history or []):
        if entry.get("role") == "user":
            return entry.get("text") or ""
    return ""



def _last_model_text(session_key) -> str:
    try:
        history = CHAT_HISTORIES.get(session_key, [])
    except Exception:
        return ""
    for entry in reversed(history or []):
        if entry.get("role") == "model":
            return entry.get("text") or ""
    return ""


def _ensure_draft(session_key) -> bool:
    if session_key in PENDING_BOOKINGS:
        return True
    if SLOT_BLOCKED.get(session_key):
        logger.info("draft recovery skipped: slot was already taken")
        return False
    model_text = _last_model_text(session_key)
    # Only the tag in the latest model reply may rebuild a draft. Recapping the
    # chat text is deliberately disabled: a reply cut before the tag made the
    # recap pick up the customer's name as the service and an old name from
    # history. _draft_from_recap stays in the module but is not called here.
    recovered = _draft_from_text(model_text)
    if not recovered:
        return False
    try:
        PENDING_BOOKINGS[session_key] = recovered
    except Exception as store_err:
        logger.error("draft recovery store failed: %r", store_err)
        return False
    logger.warning("draft recovered source=tag: %s", "|".join(str(part) for part in session_key))
    return True



_THAI_DIGIT_TABLE = str.maketrans("๐๑๒๓๔๕๖๗๘๙", "0123456789")

_THAI_MONTH_LOOKUP = {}
for _mi in range(1, 13):
    _THAI_MONTH_LOOKUP[THAI_MONTHS[_mi]] = _mi
_THAI_MONTH_LOOKUP.update({
    "มค": 1, "กพ": 2, "มีค": 3, "เมย": 4, "พค": 5, "มิย": 6,
    "กค": 7, "สค": 8, "กย": 9, "ตค": 10, "พย": 11, "ธค": 12,
    "มกรา": 1, "กุมภา": 2, "มีนา": 3, "เมษา": 4, "พฤษภา": 5, "มิถุนา": 6,
    "กรกฎา": 7, "สิงหา": 8, "กันยา": 9, "ตุลา": 10, "พฤศจิกา": 11, "ธันวา": 12,
})


def _thai_date_text(value) -> str:
    if not value:
        return "-"
    return "%d %s พ.ศ. %d" % (value.day, THAI_MONTHS[value.month], value.year + 543)


def _fix_year(year: int) -> int:
    if 2400 <= year <= 2699:
        return year - 543
    if 0 <= year <= 99:
        return (2500 + year) - 543 if year > 45 else 2000 + year
    return year


def _safe_date(year: int, month: int, day: int):
    try:
        return datetime(year, month, day).date()
    except Exception:
        return None


def _parse_booking_date(raw_value: str):
    s = _normalize_dashes((raw_value or "").translate(_THAI_DIGIT_TABLE)).strip()
    if not s:
        return None
    s = re.sub(r"\s+", " ", s)

    m = re.match(r"^(\d{4})-(\d{1,2})-(\d{1,2})$", s)
    if m:
        return _safe_date(_fix_year(int(m.group(1))), int(m.group(2)), int(m.group(3)))

    m = re.match(r"^(\d{1,4})[./\-](\d{1,2})[./\-](\d{1,4})$", s)
    if m:
        first, mid, last = m.group(1), m.group(2), m.group(3)
        if len(first) == 4:
            return _safe_date(_fix_year(int(first)), int(mid), int(last))
        if len(last) in (2, 4):
            return _safe_date(_fix_year(int(last)), int(mid), int(first))
        return None

    m = re.search(r"(\d{1,2})\s*([\u0E00-\u0E7F.]{2,12})\s*(\d{2,4})", s)
    if m:
        day = int(m.group(1))
        name = m.group(2).replace(".", "").strip()
        year = int(m.group(3))
        month = _THAI_MONTH_LOOKUP.get(name)
        if not month:
            for key, value in _THAI_MONTH_LOOKUP.items():
                if key and key in name:
                    month = value
                    break
        if month:
            return _safe_date(_fix_year(year), month, day)

    return None


def _parse_booking_time(raw_value: str):
    s = (raw_value or "").translate(_THAI_DIGIT_TABLE).strip()
    if not s:
        return None
    m = re.search(r"(\d{1,2})\s*[:.]\s*(\d{1,2})", s)
    if m:
        hour, minute = int(m.group(1)), int(m.group(2))
    else:
        m = re.search(r"(\d{1,2})\s*$", s) or re.search(r"(\d{1,2})\s*น", s)
        if not m:
            return None
        hour, minute = int(m.group(1)), 0
    if 0 <= hour <= 23 and 0 <= minute <= 59:
        return "%02d:%02d" % (hour, minute)
    return None


SYSTEM_ERROR_REPLY = "\u0e02\u0e2d\u0e2d\u0e20\u0e31\u0e22\u0e04\u0e48\u0e30 \u0e23\u0e30\u0e1a\u0e1a\u0e02\u0e31\u0e14\u0e02\u0e49\u0e2d\u0e07\u0e0a\u0e31\u0e48\u0e27\u0e04\u0e23\u0e32\u0e27 \U0001f64f\n\u0e01\u0e23\u0e38\u0e13\u0e32\u0e1e\u0e34\u0e21\u0e1e\u0e4c\u0e02\u0e49\u0e2d\u0e04\u0e27\u0e32\u0e21\u0e43\u0e2b\u0e21\u0e48\u0e2d\u0e35\u0e01\u0e04\u0e23\u0e31\u0e49\u0e07\u0e43\u0e19\u0e2d\u0e35\u0e01\u0e2a\u0e31\u0e01\u0e04\u0e23\u0e39\u0e48\u0e19\u0e30\u0e04\u0e30"

BOOKING_SAVE_TIMEOUT = float(os.getenv("BOOKING_SAVE_TIMEOUT", "10"))

_MSG_OK_CUSTOMER = "✅ บันทึกการจองคิวเรียบร้อยแล้วค่ะ!\n\n%(summary)s\n\nขอบคุณที่ใช้บริการ '%(shop)s' ค่ะ 🙏"
_MSG_OK_ADMIN = '📅 มีรายการจองคิวใหม่ [%(shop)s]\n%(summary)s'
_MSG_FAIL_ADMIN_DB = '⚠️ บันทึกคิวไม่สำเร็จ [%(shop)s]\n%(summary)s\nกรุณาบันทึกคิวด้วยตนเอง และแจ้งผู้ดูแลระบบให้ตรวจสอบครับ'
_MSG_FAIL_ADMIN = '⚠️ บันทึกคิวลง Google Sheets ไม่สำเร็จ [%(shop)s]\n%(summary)s\nกรุณาบันทึกคิวด้วยตนเอง และตรวจสอบ Apps Script / สิทธิ์ชีตด้วยครับ'
_MSG_FAIL_CUSTOMER = "ขออภัยค่ะ ระบบบันทึกคิวไม่สำเร็จชั่วคราว 🙏\nการจองของท่านยังไม่ถูกบันทึก และเจ้าหน้าที่ได้รับแจ้งแล้ว\nเจ้าหน้าที่จะรีบติดต่อกลับเพื่อยืนยันคิวนะคะ"
_MSG_DUPLICATE_CUSTOMER = "\u0e04\u0e34\u0e27\u0e19\u0e35\u0e49\u0e16\u0e39\u0e01\u0e1a\u0e31\u0e19\u0e17\u0e36\u0e01\u0e44\u0e27\u0e49\u0e41\u0e25\u0e49\u0e27\u0e04\u0e48\u0e30 \U0001f64f\n\u0e23\u0e30\u0e1a\u0e1a\u0e44\u0e14\u0e49\u0e23\u0e31\u0e1a\u0e01\u0e32\u0e23\u0e08\u0e2d\u0e07\u0e19\u0e35\u0e49\u0e01\u0e48\u0e2d\u0e19\u0e2b\u0e19\u0e49\u0e32\u0e19\u0e35\u0e49\u0e41\u0e25\u0e49\u0e27 \u0e40\u0e08\u0e49\u0e32\u0e2b\u0e19\u0e49\u0e32\u0e17\u0e35\u0e48\u0e08\u0e30\u0e15\u0e34\u0e14\u0e15\u0e48\u0e2d\u0e01\u0e25\u0e31\u0e1a\u0e40\u0e1e\u0e37\u0e48\u0e2d\u0e22\u0e37\u0e19\u0e22\u0e31\u0e19\u0e2d\u0e35\u0e01\u0e04\u0e23\u0e31\u0e49\u0e07\u0e19\u0e30\u0e04\u0e30"
_MSG_PENDING_ADMIN = "\u26a0\ufe0f \u0e1a\u0e31\u0e19\u0e17\u0e36\u0e01\u0e04\u0e34\u0e27\u0e43\u0e19\u0e23\u0e30\u0e1a\u0e1a\u0e41\u0e25\u0e49\u0e27 \u0e41\u0e15\u0e48\u0e2a\u0e48\u0e07\u0e40\u0e02\u0e49\u0e32 Google Sheets \u0e44\u0e21\u0e48\u0e2a\u0e33\u0e40\u0e23\u0e47\u0e08 [%(shop)s]\n%(summary)s\n\u0e2a\u0e32\u0e40\u0e2b\u0e15\u0e38: %(error)s\n\u0e23\u0e30\u0e1a\u0e1a\u0e08\u0e30\u0e25\u0e2d\u0e07\u0e2a\u0e48\u0e07\u0e43\u0e2b\u0e21\u0e48\u0e2d\u0e31\u0e15\u0e42\u0e19\u0e21\u0e31\u0e15\u0e34 \u0e01\u0e23\u0e38\u0e13\u0e32\u0e15\u0e23\u0e27\u0e08\u0e2a\u0e2d\u0e1a\u0e0a\u0e35\u0e15\u0e14\u0e49\u0e27\u0e22\u0e04\u0e23\u0e31\u0e1a"
_MSG_NO_DRAFT = 'ไม่พบข้อมูลการจองที่รอยืนยันค่ะ กรุณาแจ้งชื่อ เบอร์โทร บริการ และวัน-เวลาที่ต้องการอีกครั้งนะคะ'
_MSG_PROPOSE_INTRO = "ขอทวนรายละเอียดการจองคิวให้ตรวจสอบนะคะ"
_MSG_PROPOSE_ASK_CONFIRM = 'หากข้อมูลทั้งหมดถูกต้อง กรุณาพิมพ์คำว่า "ยืนยัน" เพื่อบันทึกคิว หรือแจ้งสิ่งที่ต้องการแก้ไขได้เลยค่ะ'
_MSG_PROPOSE_BAD_FIELD = "ขออภัยค่ะ ข้อมูล%(field)sยังไม่ถูกต้อง รบกวนแจ้งข้อมูลนี้ใหม่อีกครั้งนะคะ 🙏"
_MSG_PROPOSE_RETRY = "ขออภัยค่ะ ระบบยังบันทึกรายละเอียดการจองไม่สำเร็จ รบกวนพิมพ์ ชื่อ เบอร์โทร บริการ วัน และเวลา ในข้อความเดียวอีกครั้งนะคะ 🙏"
_MSG_SUMMARY = 'ชื่อลูกค้า: %(name)s\nเบอร์โทร: %(phone)s\nบริการ: %(service)s\nวัน-เวลา: %(date)s เวลา %(time)s\nหมายเหตุ: %(note)s'
_MSG_PENDING_NOTE = '- มีรายการจองที่รอยืนยันอยู่แล้ว ข้อมูลคือ: %(data)s\n- หากลูกค้ายืนยัน (เช่น "ยืนยัน", "โอเค", "ตกลง", "ใช่", "ได้เลย") ให้ตอบสั้น ๆ ว่ากำลังบันทึกคิวให้ และแนบแท็ก [BOOKING_CONFIRM] ไว้บรรทัดสุดท้าย\n- หากลูกค้าขอแก้ไขหรือเปลี่ยนข้อมูล ให้ถามเฉพาะช่องที่ต้องแก้ แล้วแนบแท็ก [BOOKING_DRAFT:...] ใหม่ทั้งก้อน\n- ห้ามถามชื่อ-เบอร์ซ้ำ หากมีข้อมูลอยู่ในรายการที่รอยืนยันแล้ว'

_CONFIRM_WORDS = 'ยืนยัน|ตกลง|โอเค|ok|okay|yes|ใช่|จองเลย|คับ|คร้าบ|ได้เลย|เค'.split("|")
_DENY_WORDS = 'ไม่|ยกเลิก|ขอแก้|ขอเปลี่ยน|ขอเพิ่ม|เดี๋ยว|รอ|ก่อน'.split("|")
_PARTICLES = 'ครับ|ค่ะ|คะ|นะ|จ้า|จ้ะ|เนอะ|ด้วย'.split("|")

_NON_THAI = re.compile("[^0-9a-zA-Z" + chr(0x0E00) + "-" + chr(0x0E7F) + "]+")



# ==== FB-04 / FB-07 reply guard (output side only, prompt untouched) ====
GUARD_KIND_PRICE = "price"
GUARD_KIND_MEDICAL = "medical"
GUARD_KIND_BOOKING_CLAIM = "booking_claim"

_PRICE_TOKEN_PATTERNS = (
    re.compile("[0-9][0-9,.]*บาท"),
    re.compile("[0-9][0-9,.]*%"),
)
_PRICE_TOKENS = (
    "ฟรี",
    "โปรโมชั่น",
    "โปรโมชัน",
    "ส่วนลด",
    "ลดราคา",
    "ราคาพิเศษ",
    "ราคาเริ่มต้น",
    "เริ่มต้นที่",
    "มัดจำ",
    "ราคาโปร",
    "ถูกกว่า",
)
_MEDICAL_TOKENS = (
    "วินิจฉัย",
    "ผลข้างเคียง",
    "จ่ายยา",
    "กินยา",
    "ทานยา",
    "ขนาดยา",
    "หยุดยา",
    "ยาปฏิชีวนะ",
    "ยาแก้อักเสบ",
    "หายขาด",
    "น่าจะเป็นโรค",
    "คุณเป็นโรค",
    "ไม่ต้องพบแพทย์",
    "ไม่ต้องไปหาหมอ",
)

_MSG_PRICE_GUARD_CUSTOMER = "ขออภัยค่ะ เรื่องค่าใช้จ่ายและโปรโมชัน ขอให้แอดมินยืนยันราคาจริงให้อีกครั้งนะคะ รบกวนรอสักครู่ เดี๋ยวทีมงานติดต่อกลับไปค่ะ"
_MSG_MEDICAL_GUARD_CUSTOMER = "ขออภัยค่ะ เรื่องการวินิจฉัยโรคและการใช้ยา ทางร้านให้คุณหมอเป็นผู้ประเมินโดยตรงนะคะ รบกวนรอสักครู่ เดี๋ยวทีมงานติดต่อกลับไปค่ะ"
_MSG_GUARD_ADMIN = "⚠️ ข้อความตอบลูกค้าถูกดักไว้ก่อนส่ง [%(shop)s]\nลูกค้า: %(user)s\nประเภท: %(kind)s (mode=%(mode)s)\nข้อความเดิม: %(original)s"


GUARD_MODES = ("off", "warn", "block")

_MSG_NEED_CONFIRM_CUSTOMER = "ขออภัยค่ะ ระบบยังไม่ได้รับการยืนยันจากคุณ จึงยังไม่มีการบันทึกนัดหมายใด ๆ กรุณาตรวจสอบรายละเอียดการจอง แล้วพิมพ์คำว่า \"ยืนยัน\" อีกครั้งหากต้องการจองจริงค่ะ"


def _guard_mode(name: str, default: str) -> str:
    """Read a guard mode on every call. Unknown values fall back to `default`."""
    value = (os.getenv(name, default) or default).strip().lower()
    if value in GUARD_MODES:
        return value
    return default if default in GUARD_MODES else "warn"


_SHADOW_ACTION_BY_STATE = {
    "new": "CREATE",
    "retry": "RESCHEDULE",
    "slot_taken": "SHADOW_VALIDATION",
    "cancelled": "CANCEL",
}
_SHADOW_COMMITS_COUNTER = {"ok": 0, "error": 0}


def _shadow_commits_enabled() -> bool:
    """SHADOW_COMMITS is read on every call, never at import (same as _guard_mode)."""
    return (os.getenv("SHADOW_COMMITS", "0") or "0").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )


BOOKING_SINKS = ("sheets", "db")


def _booking_sink() -> str:
    """Where a confirmed booking is written. Read on every call, never at import.

    Unknown values fall back to "sheets", which is the behaviour before this
    switch existed: a typo must not silently turn the sheet sync off.
    """
    value = (os.getenv("BOOKING_SINK", "sheets") or "sheets").strip().lower()
    if value in BOOKING_SINKS:
        return value
    return "sheets"


AI_MAX_TOKENS_DEFAULT = 1200


def _ai_max_tokens() -> int:
    """Reply length limit. AI_MAX_TOKENS is read on every call, never at import.

    A truncated reply loses the trailing [BOOKING_DRAFT:...] tag, so the default
    is high enough for a full recap plus tag. Non-numeric or < 1 means default.
    """
    raw = (os.getenv("AI_MAX_TOKENS") or "").strip()
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return AI_MAX_TOKENS_DEFAULT
    return value if value >= 1 else AI_MAX_TOKENS_DEFAULT


def _shadow_commit_row(shop_id, user_id, uid, db_state, booking):
    """Append one shadow ledger row. Returns (commit_id, state) or None.

    Ledger only: never touches the bookings row or the sheet, so the customer
    reply is unchanged even when SHADOW_COMMITS is on.
    """
    action = _SHADOW_ACTION_BY_STATE.get(str(db_state))
    if not action or not uid:
        return None
    new_state = {
        "booking_uid": str(uid),
        "db_state": str(db_state),
        "customer_name": str(booking.get("customer_name", "-")),
        "phone": str(booking.get("phone", "-")),
        "service_name": str(booking.get("service_name", "-")),
        "booking_date": str(booking.get("booking_date", "-")),
        "booking_time": str(booking.get("booking_time", "-")),
    }
    return db.append_commit(
        db.stream_id_for(shop_id, user_id),
        actor_type="ai",
        actor_id=str(user_id),
        action=action,
        new_state=new_state,
        intent_payload={"db_state": str(db_state), "booking_uid": str(uid)},
        rag_source_ids=[],
    )


def _guard_price_hit(compact: str) -> bool:
    if any(tok in compact for tok in _PRICE_TOKENS):
        return True
    return any(pat.search(compact) for pat in _PRICE_TOKEN_PATTERNS)


def _guard_medical_hit(compact: str) -> bool:
    return any(tok in compact for tok in _MEDICAL_TOKENS)


_BOOKING_CLAIM_TOKENS = (
    "บันทึกคิวเรียบร้อย",
    "บันทึกการจองคิวเรียบร้อย",
    "บันทึกนัดเรียบร้อย",
    "บันทึกเข้าคิวแล้ว",
    "จองเรียบร้อย",
    "จองคิวสำเร็จ",
    "จองสำเร็จ",
    "ยืนยันนัดแล้ว",
    "นัดเรียบร้อย",
    "คิวถูกบันทึก",
    "นัดถูกบันทึก",
)

_BOOKING_CLAIM_FUTURE_MARKERS = ("จะ", "กำลัง")


def _guard_booking_claim_hit(compact: str) -> bool:
    """True when the reply claims a booking is already saved.

    Only past tense counts. A "จะ" or "กำลัง" just before the token means the
    bot is still describing work it will do, so that occurrence is skipped.
    Known limit: the token list is Thai keywords only, so a reworded claim
    still gets through (fail-open, same as the price and medical guards).
    """
    for token in _BOOKING_CLAIM_TOKENS:
        start = 0
        while True:
            idx = compact.find(token, start)
            if idx < 0:
                break
            prefix = compact[max(0, idx - 6):idx]
            if not prefix.endswith(_BOOKING_CLAIM_FUTURE_MARKERS):
                return True
            start = idx + 1
    return False


def _guard_risky_reply(text: str) -> tuple:
    """FB-04 (price) / FB-07 (medical) guard. Output side only, no prompt change.

    Returns (text_out, kind, mode). kind == "" means nothing tripped.
    Modes come from env: off | warn | block. Unknown value falls back to the
    per-guard default. The booking claim guard defaults to block because a false
    "already saved" reply sends the customer home without an appointment.
    """
    if not text:
        return text, "", ""
    compact = "".join(text.split()).lower()
    medical_mode = _guard_mode("MEDICAL_GUARD_MODE", "block")
    if medical_mode != "off" and _guard_medical_hit(compact):
        if medical_mode == "block":
            return _MSG_MEDICAL_GUARD_CUSTOMER, GUARD_KIND_MEDICAL, medical_mode
        return text, GUARD_KIND_MEDICAL, medical_mode
    claim_mode = _guard_mode("BOOKING_CLAIM_GUARD_MODE", "block")
    if claim_mode != "off" and _guard_booking_claim_hit(compact):
        if claim_mode == "block":
            return _MSG_NEED_CONFIRM_CUSTOMER, GUARD_KIND_BOOKING_CLAIM, claim_mode
        return text, GUARD_KIND_BOOKING_CLAIM, claim_mode
    price_mode = _guard_mode("PRICE_GUARD_MODE", "warn")
    if price_mode != "off" and _guard_price_hit(compact):
        if price_mode == "block":
            return _MSG_PRICE_GUARD_CUSTOMER, GUARD_KIND_PRICE, price_mode
        return text, GUARD_KIND_PRICE, price_mode
    return text, "", ""




def _normalize_thai(text: str) -> str:
    t = _NON_THAI.sub("", (text or "").lower())
    for particle in _PARTICLES:
        t = t.replace(particle, "")
    return t


def _looks_like_confirm(text: str) -> bool:
    t = _normalize_thai(text)
    if not t:
        return False
    if any(d in t for d in _DENY_WORDS):
        return False
    return any(w in t for w in _CONFIRM_WORDS)


def _explicit_confirm_without_draft(text: str, session_key: tuple) -> bool:
    """True when the customer explicitly says confirm but no draft exists."""
    normalized = _normalize_thai(text)
    if "\u0e22\u0e37\u0e19\u0e22\u0e31\u0e19" not in normalized:
        return False
    return session_key not in PENDING_BOOKINGS


def _booking_summary(b: dict) -> str:
    return _MSG_SUMMARY % {
        "name": b.get("customer_name", "-"),
        "phone": b.get("phone", "-"),
        "service": b.get("service_name", "-"),
        "date": _thai_date_display(b.get("booking_date", "-")),
        "time": b.get("booking_time", "-"),
        "note": b.get("note", "-"),
    }


def _validate_propose_draft(draft: dict):
    """Validate and normalize a booking draft before it is stored.

    Returns (normalized_draft, "") when every field is usable, otherwise
    (None, first_bad_field_label). The labels match _MSG_PROPOSE_BAD_FIELD and
    are checked in the order the customer gave the data: name, phone, service,
    date, time. Date rules are the same as _commit_booking: the date must parse,
    must not be in the past (Thai date) and must not exceed BOOKING_MAX_DAYS_AHEAD
    when BOOKING_DATE_GUARD is on.
    """
    name = str(draft.get("customer_name") or "").strip()
    if not 2 <= len(name) <= 60:
        return None, "ชื่อ"

    phone = _digits_only(str(draft.get("phone") or ""))
    if not phone.startswith("0") or len(phone) not in (9, 10):
        return None, "เบอร์โทร"

    service = str(draft.get("service_name") or "").strip()
    if not service or len(service) > 80:
        return None, "บริการ"

    parsed_date = _parse_booking_date(str(draft.get("booking_date") or ""))
    if parsed_date is None:
        return None, "วันที่"
    if BOOKING_DATE_GUARD:
        today = datetime.now(THAI_TZ).date()
        if parsed_date < today or parsed_date > today + timedelta(days=BOOKING_MAX_DAYS_AHEAD):
            return None, "วันที่"

    parsed_time = _parse_booking_time(str(draft.get("booking_time") or ""))
    if parsed_time is None:
        return None, "เวลา"

    return {
        "customer_name": name,
        "phone": phone,
        "service_name": service,
        "booking_date": parsed_date.isoformat(),
        "booking_time": parsed_time,
        "note": str(draft.get("note") or "").strip()[:200] or "-",
    }, ""


_MSG_CANCEL_OK_CUSTOMER = "ยกเลิกนัดเรียบร้อยแล้วค่ะ 🙏\n\n%(summary)s\n\nขอบคุณที่แจ้งล่วงหน้าค่ะ"
_MSG_CANCEL_NONE_CUSTOMER = "ไม่พบนัดที่สามารถยกเลิกได้ค่ะ 🙏\nกรุณาติดต่อเจ้าหน้าที่เพื่อตรวจสอบอีกครั้งนะคะ"
_MSG_CANCEL_ADMIN = "⚠️ ลูกค้ายกเลิกนัด [%(shop)s]\n%(summary)s\n%(note)s"
_MSG_CANCEL_SHEET_FAIL = "กรุณาลบแถวใน Google Sheets ด้วยตนเอง (แจ้ง Apps Script ไม่สำเร็จ)"


def _cancel_summary(row: dict) -> str:
    return (
        "ชื่อลูกค้า: %s\nเบอร์โทร: %s\nบริการ: %s\nวัน-เวลา: %s %s"
        % (
            row.get("customer_name", "-"),
            row.get("phone", "-"),
            row.get("service_name", "-"),
            _thai_date_display(row.get("booking_date", "")),
            row.get("booking_time", "-"),
        )
    )


async def _cancel_booking(config: dict, session_key: tuple, user_id: str):
    """Cancel the nearest future booking of this user.

    Flips the row to cancelled in the database, appends a CANCEL commit to the
    ledger and asks the Apps Script to drop the sheet row. The sheet call is
    best effort: when it fails the admin is told to delete the row by hand and
    the customer is never told the sheet is clean.
    """
    shop_id = config["shop_id"]
    shop_name = config["shop_name"]
    PENDING_BOOKINGS.pop(session_key, None)

    try:
        row = await asyncio.to_thread(db.cancel_booking, shop_id, user_id)
    except Exception as e:
        logger.error(f"[{shop_id}] cancel_booking failed: {e!r}")
        return _MSG_CANCEL_NONE_CUSTOMER, None

    if not row:
        logger.info(f"[{shop_id}] cancel requested but no upcoming booking user={user_id}")
        return _MSG_CANCEL_NONE_CUSTOMER, None

    summary = _cancel_summary(row)
    uid = str(row.get("booking_uid", ""))
    logger.info(f"[{shop_id}] booking cancelled uid={uid[:8]}")

    if _shadow_commits_enabled():
        try:
            _shadow_res = _shadow_commit_row(shop_id, user_id, uid, "cancelled", row)
            if _shadow_res is not None:
                _SHADOW_COMMITS_COUNTER["ok"] += 1
                logger.info(f"[{shop_id}] shadow cancel commit result={_shadow_res[1]}")
        except Exception as e:
            _SHADOW_COMMITS_COUNTER["error"] += 1
            logger.error(f"[{shop_id}] shadow cancel commit failed: {e!r}")

    sink = _booking_sink()
    if sink == "db":
        logger.info(f"[{shop_id}] BOOKING_SINK=db, sheet cancel skipped uid={uid[:8]}")
        admin_alert = _MSG_CANCEL_ADMIN % {"shop": shop_name, "summary": summary, "note": ""}
    else:
        sheet_ok = False
        try:
            sheet_ok = await asyncio.wait_for(
                asyncio.to_thread(
                    cancel_booking_in_sheets,
                    apps_script_url=config.get("apps_script_url", ""),
                    customer_name=row.get("customer_name", "-"),
                    phone=row.get("phone", "-"),
                    service_name=row.get("service_name", "-"),
                    booking_date=row.get("booking_date", "-"),
                    booking_time=row.get("booking_time", "-"),
                    note=row.get("note", "-"),
                    user_id=user_id,
                    shop_id=shop_id,
                    shop_name=shop_name,
                    booking_uid=uid,
                ),
                timeout=BOOKING_SAVE_TIMEOUT,
            )
        except Exception as e:
            logger.error(f"[{shop_id}] sheet cancel failed: {e!r}")
            sheet_ok = False

        if sheet_ok:
            logger.info(f"[{shop_id}] sheet cancel ok uid={uid[:8]}")
            admin_alert = _MSG_CANCEL_ADMIN % {"shop": shop_name, "summary": summary, "note": ""}
        else:
            logger.warning(f"[{shop_id}] sheet cancel FAILED, admin must delete the row manually")
            admin_alert = _MSG_CANCEL_ADMIN % {
                "shop": shop_name,
                "summary": summary,
                "note": _MSG_CANCEL_SHEET_FAIL + "\n",
            }

    return _MSG_CANCEL_OK_CUSTOMER % {"summary": summary}, admin_alert


async def _commit_booking(config: dict, session_key: tuple, user_id: str):
    shop_id = config["shop_id"]
    shop_name = config["shop_name"]
    draft = PENDING_BOOKINGS.get(session_key)
    if not draft:
        return _MSG_NO_DRAFT, None

    # A draft can be rebuilt from the tag in the latest model reply, so it may
    # carry name/phone/service values that the propose step never accepted.
    # Reject those before any DB or Sheets call instead of booking them.
    _bad_field = ""
    try:
        _, _bad_field = _validate_propose_draft(draft)
    except Exception as validate_err:
        _bad_field = ""
        logger.error(f"[{shop_id}] draft validation failed: {validate_err!r}")
    if _bad_field in ("ชื่อ", "เบอร์โทร", "บริการ"):
        try:
            PENDING_BOOKINGS.pop(session_key, None)
            logger.warning(f"[{shop_id}] draft rejected field={_bad_field}")
        except Exception as clear_err:
            logger.error(f"[{shop_id}] draft clear failed: {clear_err!r}")
        try:
            _history = CHAT_HISTORIES.get(session_key, []) or []
            _updated = [dict(entry) for entry in _history]
            for _entry in reversed(_updated):
                if _entry.get("role") == "model":
                    _entry["text"] = _strip_draft_tag(str(_entry.get("text") or ""))
                    break
            CHAT_HISTORIES[session_key] = _updated
        except Exception as history_err:
            logger.error(f"[{shop_id}] draft tag clear failed: {history_err!r}")
        return _MSG_PROPOSE_BAD_FIELD % {"field": _bad_field}, None

    booking = dict(draft)
    raw_date = str(booking.get("booking_date", "")).strip()
    raw_time = str(booking.get("booking_time", "")).strip()

    if BOOKING_DATE_GUARD:
        parsed_date = _parse_booking_date(raw_date)
        today = datetime.now(THAI_TZ).date()
        reason = ""
        if parsed_date is None:
            reason = "unparseable date %r" % (raw_date,)
        elif parsed_date < today:
            reason = "date in the past %s" % (parsed_date.isoformat(),)
        elif parsed_date > today + timedelta(days=BOOKING_MAX_DAYS_AHEAD):
            reason = "date too far ahead %s" % (parsed_date.isoformat(),)
        if reason:
            logger.warning(f"[{shop_id}] Booking blocked: {reason}")
            _cleared = dict(PENDING_BOOKINGS.get(session_key) or {})
            _cleared["booking_date"] = ""
            PENDING_BOOKINGS[session_key] = _cleared
            if parsed_date is None:
                _bad_msg = _MSG_BAD_DATE_UNREADABLE
            elif parsed_date < today:
                _bad_msg = _MSG_BAD_DATE_CUSTOMER
            else:
                _bad_msg = _MSG_BAD_DATE_FAR
            shown_date = _thai_date_text(parsed_date) if parsed_date else (raw_date or "-")
            logger.info(f"[{shop_id}] Bad-date reply shows {shown_date!r} vs today {_thai_date_text(today)!r}")
            return _bad_msg % {"date": shown_date, "today": _thai_date_text(today)}, (
                _MSG_BAD_DATE_ADMIN
                % {"shop": shop_name, "summary": _booking_summary(booking), "date": raw_date or "-"}
            )
        booking["booking_date"] = parsed_date.isoformat()

    parsed_time = _parse_booking_time(raw_time)
    if parsed_time:
        booking["booking_time"] = parsed_time
    else:
        logger.warning(f"[{shop_id}] Booking time not normalised: {raw_time!r}")
        return _MSG_BAD_TIME_CUSTOMER % {"time": raw_time or "-"}, None

    summary = _booking_summary(booking)

    uid = ""
    db_state = "unknown"
    try:
        uid, db_state = await asyncio.to_thread(db.claim_booking, shop_id, user_id, booking)
        logger.info(f"[{shop_id}] DB claim uid={uid[:8]} state={db_state}")
        if uid:
            _remember_customer(shop_id, user_id, booking)
    except Exception as e:
        logger.error(f"[{shop_id}] DB claim failed, refusing sheet-only fallback: {e!r}")
        PENDING_BOOKINGS.pop(session_key, None)
        return _MSG_FAIL_CUSTOMER, (
            _MSG_FAIL_ADMIN_DB % {"shop": shop_name, "summary": summary}
        )

    _shadow_on = _shadow_commits_enabled()
    logger.info(f"[{shop_id}] shadow commits enabled={int(_shadow_on)} (env SHADOW_COMMITS)")
    if _shadow_on:
        try:
            _shadow_res = await asyncio.to_thread(
                _shadow_commit_row, shop_id, user_id, uid, db_state, booking
            )
            if _shadow_res is not None:
                _SHADOW_COMMITS_COUNTER["ok"] += 1
                logger.info(f"[{shop_id}] shadow commit state={db_state} result={_shadow_res[1]}")
        except Exception as e:
            _SHADOW_COMMITS_COUNTER["error"] += 1
            logger.error(f"[{shop_id}] shadow commit failed state={db_state}: {e!r}")

    if db_state == "duplicate_synced":
        PENDING_BOOKINGS.pop(session_key, None)
        logger.info(f"[{shop_id}] Duplicate booking ignored uid={uid[:8]}")
        return _MSG_DUPLICATE_CUSTOMER, None
    if db_state == "slot_taken":
        PENDING_BOOKINGS.pop(session_key, None)
        SLOT_BLOCKED[session_key] = True
        logger.warning(f"[{shop_id}] slot taken, draft cleared uid={uid[:8]}")
        return _MSG_SLOT_TAKEN_CUSTOMER % {
            "date": _thai_date_display(booking.get("booking_date", "")),
            "time": booking.get("booking_time", "-"),
        }, (_MSG_SLOT_TAKEN_ADMIN % {"shop": shop_name, "summary": summary})

    sink = _booking_sink()
    ok = False
    error_text = ""
    try:
        if sink == "db":
            ok = bool(uid)
            if not ok:
                error_text = "BOOKING_SINK=db but claim_booking wrote no row"
                logger.error(f"[{shop_id}] BOOKING_SINK=db but DB claim produced no row")
        else:
            ok = await asyncio.wait_for(
                asyncio.to_thread(
                    save_booking_to_sheets,
                    apps_script_url=config.get("apps_script_url", ""),
                    customer_name=booking.get("customer_name", "-"),
                    phone=booking.get("phone", "-"),
                    service_name=booking.get("service_name", "-"),
                    booking_date=booking.get("booking_date", "-"),
                    booking_time=booking.get("booking_time", "-"),
                    note=booking.get("note", "-"),
                    user_id=user_id,
                    shop_id=shop_id,
                    shop_name=shop_name,
                    booking_uid=uid,
                ),
                timeout=BOOKING_SAVE_TIMEOUT,
            )
    except Exception as e:
        error_text = str(e).strip() or type(e).__name__
        logger.error(f"[{shop_id}] Sheet sync failed or timed out: {e!r}")
        ok = False

    PENDING_BOOKINGS.pop(session_key, None)

    if ok:
        if uid:
            try:
                await asyncio.to_thread(db.mark_synced, uid)
            except Exception as e:
                logger.error(f"[{shop_id}] mark_synced failed uid={uid[:8]}: {e!r}")
        return (
            _MSG_OK_CUSTOMER % {"shop": shop_name, "summary": summary},
            _MSG_OK_ADMIN % {"shop": shop_name, "summary": summary},
        )

    error_text = error_text or "Apps Script returned failure"

    if not uid:
        logger.error(f"[{shop_id}] Booking lost: no DB row after sink={sink}")
        fail_admin = _MSG_FAIL_ADMIN_DB if sink == "db" else _MSG_FAIL_ADMIN
        return _MSG_FAIL_CUSTOMER, (fail_admin % {"shop": shop_name, "summary": summary})

    try:
        await asyncio.to_thread(db.mark_failed, uid, error_text)
    except Exception as e:
        logger.error(f"[{shop_id}] mark_failed failed uid={uid[:8]}: {e!r}")

    logger.warning(f"[{shop_id}] Booking kept in DB as pending_sync uid={uid[:8]}")
    return (
        _MSG_OK_CUSTOMER % {"shop": shop_name, "summary": summary},
        (
            _MSG_PENDING_ADMIN % {"shop": shop_name, "summary": summary, "error": error_text[:120]},
            error_text[:200],
        ),
    )


PROPOSE_BOOKING_TOOL_NAME = "propose_booking"
AI_BOOKING_TOOL_OFF_VALUES = ("0", "false", "off", "no")


def _ai_booking_tool_enabled() -> bool:
    """AI_BOOKING_TOOL is read on every call, never at import.

    Unset or blank means enabled (default "1"); 0/false/off/no turns the tool
    off and keeps only the legacy [BOOKING_DRAFT] tag path.
    """
    raw = os.getenv("AI_BOOKING_TOOL")
    if raw is None or not raw.strip():
        return True
    return raw.strip().lower() not in AI_BOOKING_TOOL_OFF_VALUES


def _propose_booking_tool() -> dict:
    """OpenAI-compatible function schema for propose_booking."""
    return {
        "type": "function",
        "function": {
            "name": PROPOSE_BOOKING_TOOL_NAME,
            "description": (
                "บันทึกรายละเอียดการจองคิวเมื่อลูกค้าให้ข้อมูลครบทั้ง 5 อย่าง "
                "(ชื่อ เบอร์โทร บริการ วันที่ เวลา) ระบบจะสรุปให้ลูกค้าเอง"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "customer_name": {"type": "string", "description": "ชื่อลูกค้า"},
                    "phone": {"type": "string", "description": "เบอร์โทรศัพท์ของลูกค้า"},
                    "service_name": {"type": "string", "description": "บริการที่ต้องการจอง"},
                    "booking_date": {"type": "string", "description": "วันที่จอง รูปแบบ YYYY-MM-DD ปี ค.ศ."},
                    "booking_time": {"type": "string", "description": "เวลาจอง รูปแบบ HH:MM"},
                    "note": {"type": "string", "description": "หมายเหตุเพิ่มเติม (ไม่บังคับ)"},
                },
                "required": ["customer_name", "phone", "service_name", "booking_date", "booking_time"],
            },
        },
    }


def _booking_draft_tag_from_tool_calls(tool_calls, shop_id: str) -> str:
    """Turn the last valid propose_booking call into the existing tag format.

    The rest of the reply pipeline already understands [BOOKING_DRAFT:...], so
    the tool output is appended to the model text in that shape. A call with
    unreadable arguments or another function name is skipped with a warning and
    never raises. When the model calls the tool more than once the last valid
    call wins.
    """
    tag = ""
    for call in tool_calls or []:
        if not isinstance(call, dict):
            logger.warning(f"[{shop_id}] tool call skipped: not an object")
            continue
        function = call.get("function")
        if not isinstance(function, dict):
            logger.warning(f"[{shop_id}] tool call skipped: no function object")
            continue
        name = function.get("name")
        if name != PROPOSE_BOOKING_TOOL_NAME:
            logger.warning(f"[{shop_id}] tool call skipped: unexpected name={name!r}")
            continue
        arguments = function.get("arguments")
        try:
            parsed = json.loads(arguments) if isinstance(arguments, str) else arguments
        except Exception as e:
            logger.warning(f"[{shop_id}] propose_booking arguments are not valid JSON: {e!r}")
            continue
        if not isinstance(parsed, dict):
            logger.warning(f"[{shop_id}] propose_booking arguments are not a JSON object")
            continue
        tag = "[BOOKING_DRAFT:%s]" % json.dumps(parsed, ensure_ascii=False)
    if tag:
        logger.info(f"[{shop_id}] propose_booking tool call received")
    return tag


async def _call_groq(
    groq_api_key: str,
    system_instruction: str,
    history: list[dict[str, str]],
    user_message: str,
    shop_id: str,
    timeout_sec: float = 8.0,
    enable_booking_tool: bool = False,
) -> str | None:
    messages = [{"role": "system", "content": system_instruction}]
    for msg in history:
        role = "assistant" if msg["role"] == "model" else "user"
        messages.append({"role": role, "content": msg["text"]})
    messages.append({"role": "user", "content": user_message})
    max_tokens = _ai_max_tokens()
    use_tools = bool(enable_booking_tool) and _ai_booking_tool_enabled()

    async with httpx.AsyncClient(timeout=timeout_sec) as http_client:
        for model in GROQ_PRIMARY_MODELS:
            try:
                t0 = time.time()
                request_body = {
                    "model": model,
                    "messages": messages,
                    "temperature": 0.3,
                    "max_tokens": max_tokens,
                }
                if use_tools:
                    request_body["tools"] = [_propose_booking_tool()]
                    request_body["tool_choice"] = "auto"
                res = await http_client.post(
                    "https://api.groq.com/openai/v1/chat/completions",
                    headers={
                        "Authorization": f"Bearer {groq_api_key}",
                        "Content-Type": "application/json",
                    },
                    json=request_body,
                )
                res.raise_for_status()
                data = res.json()
                choice = data["choices"][0]
                message = choice["message"]
                tool_tag = ""
                if use_tools:
                    tool_tag = _booking_draft_tag_from_tool_calls(message.get("tool_calls"), shop_id)
                if tool_tag:
                    body = _strip_draft_tag(str(message.get("content") or "")).strip()
                    text = (body + "\n" + tool_tag) if body else tool_tag
                else:
                    text = message["content"].strip()
                if choice.get("finish_reason") == "length":
                    logger.warning(
                        f"[{shop_id}] Groq ({model}) reply truncated: "
                        f"finish_reason=length max_tokens={max_tokens}"
                    )
                logger.info(f"[{shop_id}] Groq ({model}) responded in {time.time() - t0:.2f}s")
                return text
            except Exception as e:
                logger.warning(f"[{shop_id}] Groq ({model}) failed: {e}")
                _cool_if_fatal("groq", e)
    return None


_PROVIDER_COOLDOWN = {}
COOLDOWN_AUTH = float(os.getenv("PROVIDER_COOLDOWN_AUTH", "900"))
COOLDOWN_RATE = float(os.getenv("PROVIDER_COOLDOWN_RATE", "60"))


def _provider_ready(name: str) -> bool:
    return time.time() >= _PROVIDER_COOLDOWN.get(name, 0)


def _cool_provider(name: str, seconds: float, reason: str) -> None:
    _PROVIDER_COOLDOWN[name] = time.time() + seconds
    logger.warning("provider %s cooling down %ds (%s)", name, int(seconds), reason)


def _cool_if_fatal(name: str, exc: BaseException) -> None:
    msg = repr(exc)
    if "404" in msg or "Not Found" in msg or "not_found" in msg:
        _cool_provider(name, COOLDOWN_AUTH, "model unavailable")
    elif "401" in msg or "403" in msg or "Unauthorized" in msg or "Forbidden" in msg or "PERMISSION_DENIED" in msg:
        _cool_provider(name, COOLDOWN_AUTH, "auth rejected")
    elif "429" in msg or "RESOURCE_EXHAUSTED" in msg or "Too Many Requests" in msg:
        _cool_provider(name, COOLDOWN_RATE, "rate limited")


async def _call_openai(
    api_key: str,
    models: list,
    system_instruction: str,
    history: list,
    user_message: str,
    shop_id: str,
    timeout_sec: float = 10.0,
    enable_booking_tool: bool = False,
):
    messages = [{"role": "system", "content": system_instruction}]
    for msg in history:
        role = "assistant" if msg["role"] == "model" else "user"
        messages.append({"role": role, "content": msg["text"]})
    messages.append({"role": "user", "content": user_message})
    max_tokens = _ai_max_tokens()
    use_tools = bool(enable_booking_tool) and _ai_booking_tool_enabled()

    async with httpx.AsyncClient(timeout=timeout_sec) as http_client:
        for model in models:
            try:
                t0 = time.time()
                request_body = {
                    "model": model,
                    "messages": messages,
                    "temperature": 0.3,
                    "max_tokens": max_tokens,
                }
                if use_tools:
                    request_body["tools"] = [_propose_booking_tool()]
                    request_body["tool_choice"] = "auto"
                res = await http_client.post(
                    "https://api.openai.com/v1/chat/completions",
                    headers={
                        "Authorization": f"Bearer {api_key}",
                        "Content-Type": "application/json",
                    },
                    json=request_body,
                )
                res.raise_for_status()
                data = res.json()
                choice = data["choices"][0]
                message = choice["message"]
                tool_tag = ""
                if use_tools:
                    tool_tag = _booking_draft_tag_from_tool_calls(message.get("tool_calls"), shop_id)
                if tool_tag:
                    body = _strip_draft_tag(str(message.get("content") or "")).strip()
                    text = (body + "\n" + tool_tag) if body else tool_tag
                else:
                    text = (message["content"] or "").strip()
                if choice.get("finish_reason") == "length":
                    logger.warning(
                        f"[{shop_id}] OpenAI ({model}) reply truncated: "
                        f"finish_reason=length max_tokens={max_tokens}"
                    )
                if not text:
                    logger.warning(f"[{shop_id}] OpenAI ({model}) returned empty text")
                    continue
                logger.info(f"[{shop_id}] OpenAI ({model}) responded in {time.time() - t0:.2f}s")
                return text
            except Exception as e:
                logger.warning(f"[{shop_id}] OpenAI ({model}) failed: {e}")
                _cool_if_fatal("openai", e)
    return None


async def _call_gemini_fallback(
    config: dict,
    system_instruction: str,
    history: list[dict[str, str]],
    user_message: str,
    shop_id: str,
    t0: float,
    timeout_ms: int = 8000,
) -> str | None:
    if not config.get("ai_api_key"):
        return None
    client = genai.Client(
        api_key=config["ai_api_key"],
        http_options={"timeout": timeout_ms},
    )
    gemini_contents = [
        types.Content(role=m["role"], parts=[types.Part.from_text(text=m["text"])])
        for m in history
    ] + [types.Content(role="user", parts=[types.Part.from_text(text=user_message)])]

    for model_name in config["models"]:
        try:
            t_call = time.time()
            response = await asyncio.to_thread(
                client.models.generate_content,
                model=model_name,
                contents=gemini_contents,
                config=types.GenerateContentConfig(
                    system_instruction=system_instruction,
                    temperature=0.3,
                    max_output_tokens=_ai_max_tokens(),
                ),
            )
            if response.text:
                logger.info(f"[{shop_id}] Gemini fallback ({model_name}) responded in {time.time() - t_call:.2f}s (total {time.time() - t0:.2f}s)")
                return response.text.strip()
        except Exception as e:
            logger.warning(f"[{shop_id}] Gemini fallback ({model_name}) failed after {time.time() - t0:.2f}s: {e}")
            _cool_if_fatal("gemini", e)
    return None


async def ask_shop_ai(config: dict, user_id: str, user_message: str) -> tuple[str, str | None, str | None]:
    t0 = time.time()
    shop_id = config["shop_id"]
    shop_name = config["shop_name"]
    session_key = (shop_id, user_id)
    booking_alert_to_admin: str | None = None
    handover_alert_to_admin: str | None = None
    clean_msg = user_message.strip()
    _remember_customer(shop_id, user_id)

    # =========================================================================
    # 0. FAST-PATH: customer confirmed -> commit to sheet now (await in _commit_booking)
    # =========================================================================
    if config.get("enable_booking") and (config.get("apps_script_url") or _booking_sink() == "db"):
        if _looks_like_confirm(clean_msg) and _ensure_draft(session_key):
            reply_text, booking_alert_to_admin = await _commit_booking(config, session_key, user_id)
            logger.info(f"[{shop_id}] Fast-path booking handled in {time.time() - t0:.2f}s")
            return reply_text, booking_alert_to_admin, None

    # 1. ดึงข้อมูลความรู้ของร้านจาก RAM Cache
    if config.get("enable_booking") and _explicit_confirm_without_draft(clean_msg, session_key):
        logger.error(f"[{shop_id}] confirm without draft and none recoverable. LAST MODEL={_last_model_text(session_key)[-320:]!r}")
        return _MSG_NO_DRAFT, None, None

    knowledge_parts = []
    if config.get("static_knowledge"):
        knowledge_parts.append(config["static_knowledge"])
    if config.get("enable_sheets") and config.get("apps_script_url"):
        sheets_text = await _get_cached_knowledge(shop_id, config["apps_script_url"])
        if sheets_text:
            knowledge_parts.append(sheets_text)

    combined_knowledge = "\n\n".join(knowledge_parts) if knowledge_parts else "ยังไม่มีข้อมูลร้านค้าเพิ่มเติม"

    # 2. สร้าง System Instruction
    if config.get("enable_booking"):
        booking_rule = (
            "- หากลูกค้าต้องการจองคิว ให้สอบถาม ชื่อ, เบอร์โทร, บริการที่ต้องการ, วันที่ และเวลา ให้ครบถ้วน\n"
            "- หากมีฟังก์ชัน propose_booking: เมื่อได้ข้อมูลครบทั้ง 5 อย่าง (ชื่อ เบอร์โทร บริการ วันที่ เวลา) ให้เรียกฟังก์ชัน propose_booking ทันที โดยไม่ต้องพิมพ์สรุปรายละเอียดเองและไม่ต้องบอกให้ลูกค้าพิมพ์ยืนยัน (ระบบจะสรุปให้ลูกค้าเอง)\n"
            "- หากมีฟังก์ชัน propose_booking และลูกค้าขอแก้ไขข้อมูล ให้เรียกฟังก์ชัน propose_booking ซ้ำด้วยข้อมูลใหม่ทั้งชุด\n"
            "- หากไม่มีฟังก์ชัน propose_booking ให้ใช้แท็ก [BOOKING_DRAFT:...] ตามเดิม และใช้กฎการทวนรายละเอียดด้านล่าง\n"
            "- เมื่อได้ข้อมูลครบแล้ว ให้ทวนรายละเอียดให้ลูกค้าตรวจสอบและแจ้งให้ลูกค้าพิมพ์คำว่า 'ยืนยัน'\n"
            + _DATE_RULE
            + "- ทุกครั้งที่ทวนรายละเอียดการจองครบแล้ว ให้แนบแท็ก JSON บรรทัดล่างสุดเสมอ:\n"
            '  [BOOKING_DRAFT:{"customer_name":"...","phone":"...","service_name":"...","booking_date":"YYYY-MM-DD","booking_time":"HH:MM","note":"-"}]\n'
            "- หากลูกค้าเปลี่ยนใจหรือยกเลิกการจองคิว ให้ตอบรับอย่างสุภาพและแนบแท็ก [CANCEL_BOOKING] ไว้บรรทัดสุดท้าย"
        )
    else:
        booking_rule = "- ร้านนี้ยังไม่เปิดระบบจองคิวอัตโนมัติ หากลูกค้าต้องการจองคิวให้แจ้งแอดมินติดต่อกลับ และใส่แท็ก [HANDOVER:ลูกค้าต้องการจองคิว] ไว้บรรทัดสุดท้าย"

    pending_note = ""
    pending_booking = PENDING_BOOKINGS.get(session_key)
    if config.get("enable_booking") and pending_booking:
        pending_note = "\n" + (_MSG_PENDING_NOTE % {"data": json.dumps(pending_booking, ensure_ascii=False)})

    customer_memory_note = _customer_memory_note(shop_id, user_id)
    system_instruction = f"""คุณคือผู้ช่วยแอดมินอัจฉริยะของ '{shop_name}'
เวลาปัจจุบันคือ: {_get_thai_now_text()}
- บรรทัดเวลาปัจจุบันนี้คือแหล่งความจริงเดียวเรื่องวันที่: ก่อนตอบ ถ้าจะเอ่ยวัน เดือน ปี หรือวันในสัปดาห์ ให้อ่านจากบรรทัดนี้ ห้ามเดาจากความจำ
- ถ้าเอ่ย "วันนี้" "พรุ่งนี้" หรือ "มะรืนนี้" ต้องคำนวณวันที่จริงจากเวลาปัจจุบันก่อน แล้วเขียนวันที่จริงกำกับเสมอ
{customer_memory_note}

กฎการทำงาน:
1. ตอบคำถามลูกค้าด้วยภาษาไทยที่สุภาพ เป็นกันเอง กระชับ และเข้าใจง่าย (ห้ามใช้ตัวหนา ** ในข้อความตอบกลับ)
2. อ้างอิงข้อมูลจากฐานความรู้ของร้านด้านล่างนี้เป็นหลัก ห้ามแต่งราคาหรือโปรโมชันขึ้นมาเอง หากไม่มีข้อมูลหรือลูกค้าต้องการคุยกับแอดมินโดยตรง ให้แจ้งลูกค้าอย่างสุภาพและใส่แท็ก [HANDOVER:ระบุสาเหตุสั้นๆ] ไว้บรรทัดสุดท้าย (ห้ามใส่ [HANDOVER] ซ้อนในข้อความที่มี [BOOKING_DRAFT] หรือ [CANCEL_BOOKING])
3. {booking_rule}{pending_note}

=== ข้อมูลร้านค้าและบริการ ===
{combined_knowledge}
"""

    history = CHAT_HISTORIES.get(session_key, [])
    raw_text: str | None = None

    # 3-4. Provider chain (order via AI_PROVIDER_ORDER env)
    groq_key = config.get("groq_api_key") or os.getenv("GROQ_API_KEY", "").strip()
    openai_key = config.get("openai_api_key") or os.getenv("OPENAI_API_KEY", "").strip()

    for provider in PROVIDER_ORDER:
        if not _provider_ready(provider):
            logger.info(f"[{shop_id}] provider={provider} skipped: cooling down")
            continue
        if provider == "openai":
            if not openai_key:
                logger.warning(f"[{shop_id}] provider=openai skipped: OPENAI_API_KEY not set")
                continue
            raw_text = await _call_openai(
                api_key=openai_key,
                models=config.get("openai_models") or ["gpt-4o-mini"],
                system_instruction=system_instruction,
                history=history,
                user_message=user_message,
                shop_id=shop_id,
                timeout_sec=float(os.getenv("OPENAI_TIMEOUT", "10")),
                enable_booking_tool=bool(config.get("enable_booking")),
            )
        elif provider == "groq":
            if not groq_key:
                logger.warning(f"[{shop_id}] provider=groq skipped: GROQ_API_KEY not set")
                continue
            raw_text = await _call_groq(
                groq_api_key=groq_key,
                system_instruction=system_instruction,
                history=history,
                user_message=user_message,
                shop_id=shop_id,
                timeout_sec=float(os.getenv("GROQ_TIMEOUT", "8")),
                enable_booking_tool=bool(config.get("enable_booking")),
            )
        elif provider == "gemini":
            raw_text = await _call_gemini_fallback(
                config=config,
                system_instruction=system_instruction,
                history=history,
                user_message=user_message,
                shop_id=shop_id,
                t0=t0,
                timeout_ms=int(os.getenv("GEMINI_TIMEOUT_MS", "8000")),
            )
        else:
            logger.warning(f"[{shop_id}] unknown provider '{provider}' in AI_PROVIDER_ORDER, skipped")
            continue

        if raw_text:
            logger.info(f"[{shop_id}] answered by {provider}")
            break

    if not raw_text:
        logger.error(f"[{shop_id}] ALL PROVIDERS FAILED order={PROVIDER_ORDER} " f"openai={'yes' if openai_key else 'no'} groq={'yes' if groq_key else 'no'} " f"gemini={'yes' if config.get('ai_api_key') else 'no'}")
        return "ขออภัยค่ะ ขณะนี้ระบบ AI มีผู้ใช้งานหนาแน่นชั่วคราว รบกวนพิมพ์ข้อความใหม่อีกครั้งในสักครู่นะคะ 🙏", None, None

    # 5. บันทึกประวัติแชท (เก็บสูงสุด 8 ข้อความล่าสุด)
    new_history = history + [
        {"role": "user", "text": user_message},
        {"role": "model", "text": raw_text},
    ]
    CHAT_HISTORIES[session_key] = new_history[-8:]

    # 6. ดึงข้อมูลจากแท็กคำสั่งและลบแท็กทั้งหมดออกจากข้อความลูกค้า
    has_booking_action = False

    if "[CANCEL_BOOKING]" in raw_text:
        has_booking_action = True
        raw_text = re.sub(r"\[CANCEL_BOOKING\]", "", raw_text, flags=re.IGNORECASE).strip()
        logger.info(f"[{shop_id}] CANCEL_BOOKING tag received")
        cancel_reply, cancel_alert = await _cancel_booking(config, session_key, user_id)
        return cancel_reply, cancel_alert, None

    confirm_requested = False
    if "[BOOKING_CONFIRM]" in raw_text:
        confirm_requested = True
        has_booking_action = True
        raw_text = re.sub(r"\[BOOKING_CONFIRM\]", "", raw_text, flags=re.IGNORECASE).strip()

    draft = _draft_from_text(raw_text)
    propose_reply: str | None = None
    if draft is not None:
        has_booking_action = True
        normalized_draft, bad_field = _validate_propose_draft(draft)
        if normalized_draft is not None:
            try:
                PENDING_BOOKINGS[session_key] = normalized_draft
                SLOT_BLOCKED.pop(session_key, None)
                logger.info(f"[{shop_id}] draft stored key={PENDING_BOOKINGS._encode(session_key)}")
                _remember_customer(shop_id, user_id, normalized_draft)
            except Exception as store_err:
                logger.error(f"[{shop_id}] draft store FAILED: {store_err!r}")
            propose_reply = (
                _MSG_PROPOSE_INTRO
                + "\n\n"
                + _booking_summary(normalized_draft)
                + "\n\n"
                + _MSG_PROPOSE_ASK_CONFIRM
            )
        else:
            # The new draft is unusable: drop the old one too, so the customer
            # cannot confirm stale data by accident.
            PENDING_BOOKINGS.pop(session_key, None)
            logger.warning(f"[{shop_id}] draft rejected field={bad_field} RAW TAIL={raw_text[-320:]!r}")
            propose_reply = _MSG_PROPOSE_BAD_FIELD % {"field": bad_field}
    elif "BOOKING_DRAFT" in raw_text:
        logger.error(f"[{shop_id}] BOOKING_DRAFT tag unreadable RAW TAIL={raw_text[-320:]!r}")
    raw_text = _strip_draft_tag(raw_text).strip()
    if propose_reply is not None:
        # Code-built reply: it is a booking action, so it skips the date fixes
        # and the price/medical guard exactly like the other booking actions.
        return propose_reply, None, None

    handover_match = re.search(r"\[HANDOVER:(.*?)\]", raw_text, re.DOTALL)
    if handover_match and not has_booking_action:
        reason = handover_match.group(1).strip()
        handover_alert_to_admin = (
            f"🔔 แจ้งเตือนส่งต่อแอดมิน [{shop_name}]\n"
            f"ลูกค้า: {user_id}\n"
            f"ข้อความล่าสุด: {user_message}\n"
            f"สาเหตุ: {reason}"
        )
    raw_text = re.sub(r"\[HANDOVER:.*?\]", "", raw_text, flags=re.DOTALL).strip()

    # ลบดอกจัน Markdown (**) ออกทุกกรณีเพื่อให้ข้อความบน LINE สะอาด
    propose_retry_required = False
    if (
        config.get("enable_booking")
        and not has_booking_action
        and _PHONE_IN_TEXT.search(raw_text)
    ):
        logger.warning(
            f"[{shop_id}] AI reply looks like a booking summary but no tag was attached. RAW TAIL={raw_text[-320:]!r}"
        )
        if "ยืนยัน" in raw_text and ("เวลา" in raw_text or "วันที่" in raw_text):
            logger.warning(
                f"[{shop_id}] propose retry: reply asks to confirm without a draft. RAW TAIL={raw_text[-320:]!r}"
            )
            propose_retry_required = True

    raw_text = _fix_weekday_in_text(_thai_dates_in_text(raw_text.replace("**", "").strip()))
    _before_day_fix = raw_text
    raw_text, day_fixes = _fix_relative_day_in_text(raw_text)
    if day_fixes:
        logger.warning(
            f"[{shop_id}] relative day corrected {day_fixes} ORIGINAL TAIL={_before_day_fix[-320:]!r}"
        )

    if confirm_requested:
        commit_reply, commit_alert = await _commit_booking(config, session_key, user_id)
        logger.info(f"[{shop_id}] AI-path booking commit in {time.time() - t0:.2f}s")
        return commit_reply, commit_alert, None

    if raw_text and not has_booking_action:
        _guarded_text, _guard_kind, _guard_mode = _guard_risky_reply(raw_text)
        if _guard_kind:
            logger.warning(
                f"[{shop_id}] reply guard tripped kind={_guard_kind} mode={_guard_mode} RAW TAIL={raw_text[-320:]!r}"
            )
            _guard_alert = _MSG_GUARD_ADMIN % {
                "shop": shop_name,
                "user": user_id,
                "kind": _guard_kind,
                "mode": _guard_mode,
                "original": " ".join(raw_text.split())[:300],
            }
            handover_alert_to_admin = (
                _guard_alert
                if not handover_alert_to_admin
                else _guard_alert + " / " + handover_alert_to_admin
            )
            raw_text = _guarded_text
    if propose_retry_required:
        # The customer is asked to send the details again, so the previous draft
        # must not survive. Otherwise the next "confirm" would commit stale data.
        try:
            PENDING_BOOKINGS.pop(session_key, None)
            logger.warning(f"[{shop_id}] propose retry: stale draft cleared")
        except Exception as clear_err:
            logger.error(f"[{shop_id}] propose retry: stale draft clear FAILED: {clear_err!r}")
        return _MSG_PROPOSE_RETRY, booking_alert_to_admin, handover_alert_to_admin
    reply_text = raw_text if raw_text else "ขออภัยค่ะ ระบบไม่สามารถประมวลผลคำตอบได้ในขณะนี้"
    return reply_text, booking_alert_to_admin, handover_alert_to_admin
