import os
import re
import time
import json
import httpx
import asyncio
from datetime import datetime, timezone, timedelta
from google import genai
from google.genai import types
from sheets_service import get_shop_knowledge, save_booking_to_sheets

# เก็บประวัติแชท (จำ 8 ข้อความล่าสุด), คิวรอยืนยัน และ Cache ข้อมูลร้านใน RAM
CHAT_HISTORIES: dict[tuple[str, str], list[dict[str, str]]] = {}
PENDING_BOOKINGS: dict[tuple[str, str], dict] = {}
KNOWLEDGE_CACHE: dict[str, tuple[float, str]] = {}
CACHE_TTL_SECONDS = int(os.getenv("KNOWLEDGE_CACHE_TTL", "60"))  # seconds; 0 = always fresh

GROQ_PRIMARY_MODELS = [
    "openai/gpt-oss-120b",
    "llama-3.3-70b-versatile",
]

PROVIDER_ORDER = [
    p.strip().lower()
    for p in os.getenv("AI_PROVIDER_ORDER", "groq,openai,gemini").split(",")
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
        print(f"[{shop_id}] Sheets fetch timeout/error: {e}")
    # return stale value but do NOT extend its TTL
    return cached[1] if cached else ""


def clear_knowledge_cache(shop_id: str) -> int:
    targets = [k for k in KNOWLEDGE_CACHE if k.split("|")[0] == shop_id]
    for k in targets:
        KNOWLEDGE_CACHE.pop(k, None)
    return len(targets)



BOOKING_SAVE_TIMEOUT = float(os.getenv("BOOKING_SAVE_TIMEOUT", "10"))

_MSG_OK_CUSTOMER = "✅ บันทึกการจองคิวเรียบร้อยแล้วค่ะ!\n\n%(summary)s\n\nขอบคุณที่ใช้บริการ '%(shop)s' ค่ะ 🙏"
_MSG_OK_ADMIN = '📅 มีรายการจองคิวใหม่ [%(shop)s]\n%(summary)s'
_MSG_FAIL_ADMIN = '⚠️ บันทึกคิวลง Google Sheets ไม่สำเร็จ [%(shop)s]\n%(summary)s\nกรุณาบันทึกคิวด้วยตนเอง และตรวจสอบ Apps Script / สิทธิ์ชีตด้วยครับ'
_MSG_FAIL_CUSTOMER = 'ขออภัยค่ะ ระบบบันทึกคิวขัดข้องชั่วคราว 🙏\nการจองของท่านยังไม่ถูกบันทึก เจ้าหน้าที่จะรีบติดต่อกลับโดยเร็วค่ะ\nหรือพิมพ์ "ยืนยัน" อีกครั้งเพื่อลองใหม่นะคะ'
_MSG_NO_DRAFT = 'ไม่พบข้อมูลการจองที่รอยืนยันค่ะ รบวนแจ้งชื่อ เบอร์โทร บริการ และวัน-เวลาที่ต้องการอีกครั้งนะคะ'
_MSG_SUMMARY = 'ชื่อลูกค้า: %(name)s\nเบอร์โทร: %(phone)s\nบริการ: %(service)s\nวัน-เวลา: %(date)s เวลา %(time)s\nหมายเหตุ: %(note)s'
_MSG_PENDING_NOTE = '- มีรายการจองที่รอยืนยันอยู่แล้ว ข้อมูลคือ: %(data)s\n- หากลูกค้ายืนยัน (เช่น "ยืนยัน", "โอเค", "ตกลง", "ใช่", "ได้เลย") ให้ตอบสั้น ๆ ว่ากำลังบันทึกคิวให้ และแนบแท็ก [BOOKING_CONFIRM] ไว้บรรทัดสุดท้าย\n- หากลูกค้าขอแก้ไขหรือเปลี่ยนข้อมูล ให้ถามเฉพาะช่องที่ต้องแก้ แล้วแนบแท็ก [BOOKING_DRAFT:...] ใหม่ทั้งก้อน\n- ห้ามถามชื่อ-เบอร์ซ้ำ หากมีข้อมูลอยู่ในรายการที่รอยืนยันแล้ว'

_CONFIRM_WORDS = 'ยืนยัน|ตกลง|โอเค|ok|okay|yes|ใช่|จองเลย|คับ|คร้าบ|ได้เลย|เค'.split("|")
_DENY_WORDS = 'ไม่|ยกเลิก|ขอแก้|ขอเปลี่ยน|ขอเพิ่ม|เดี๋ยว|รอ|ก่อน'.split("|")
_PARTICLES = 'ครับ|ค่ะ|คะ|นะ|จ้า|จ้ะ|เนอะ|ด้วย'.split("|")

_NON_THAI = re.compile("[^0-9a-zA-Z" + chr(0x0E00) + "-" + chr(0x0E7F) + "]+")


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


def _booking_summary(b: dict) -> str:
    return _MSG_SUMMARY % {
        "name": b.get("customer_name", "-"),
        "phone": b.get("phone", "-"),
        "service": b.get("service_name", "-"),
        "date": b.get("booking_date", "-"),
        "time": b.get("booking_time", "-"),
        "note": b.get("note", "-"),
    }


async def _commit_booking(config: dict, session_key: tuple, user_id: str):
    shop_id = config["shop_id"]
    shop_name = config["shop_name"]
    b = PENDING_BOOKINGS.get(session_key)
    if not b:
        return _MSG_NO_DRAFT, None

    summary = _booking_summary(b)
    ok = False
    try:
        ok = await asyncio.wait_for(
            asyncio.to_thread(
                save_booking_to_sheets,
                apps_script_url=config.get("apps_script_url", ""),
                customer_name=b.get("customer_name", "-"),
                phone=b.get("phone", "-"),
                service_name=b.get("service_name", "-"),
                booking_date=b.get("booking_date", "-"),
                booking_time=b.get("booking_time", "-"),
                note=b.get("note", "-"),
                user_id=user_id,
                shop_id=shop_id,
                shop_name=shop_name,
            ),
            timeout=BOOKING_SAVE_TIMEOUT,
        )
    except Exception as e:
        print(f"[{shop_id}] Booking save failed or timed out: {e}")
        ok = False

    if not ok:
        print(f"[{shop_id}] Booking NOT saved - keeping draft for retry")
        return _MSG_FAIL_CUSTOMER, (_MSG_FAIL_ADMIN % {"shop": shop_name, "summary": summary})

    PENDING_BOOKINGS.pop(session_key, None)
    return (
        _MSG_OK_CUSTOMER % {"shop": shop_name, "summary": summary},
        _MSG_OK_ADMIN % {"shop": shop_name, "summary": summary},
    )


async def _call_groq(
    groq_api_key: str,
    system_instruction: str,
    history: list[dict[str, str]],
    user_message: str,
    shop_id: str,
    timeout_sec: float = 8.0,
) -> str | None:
    messages = [{"role": "system", "content": system_instruction}]
    for msg in history:
        role = "assistant" if msg["role"] == "model" else "user"
        messages.append({"role": role, "content": msg["text"]})
    messages.append({"role": "user", "content": user_message})

    async with httpx.AsyncClient(timeout=timeout_sec) as http_client:
        for model in GROQ_PRIMARY_MODELS:
            try:
                t0 = time.time()
                res = await http_client.post(
                    "https://api.groq.com/openai/v1/chat/completions",
                    headers={
                        "Authorization": f"Bearer {groq_api_key}",
                        "Content-Type": "application/json",
                    },
                    json={
                        "model": model,
                        "messages": messages,
                        "temperature": 0.3,
                        "max_tokens": 450,
                    },
                )
                res.raise_for_status()
                data = res.json()
                text = data["choices"][0]["message"]["content"].strip()
                print(f"[{shop_id}] Groq ({model}) responded in {time.time() - t0:.2f}s")
                return text
            except Exception as e:
                print(f"[{shop_id}] Groq ({model}) failed: {e}")
    return None


async def _call_openai(
    api_key: str,
    models: list,
    system_instruction: str,
    history: list,
    user_message: str,
    shop_id: str,
    timeout_sec: float = 10.0,
):
    messages = [{"role": "system", "content": system_instruction}]
    for msg in history:
        role = "assistant" if msg["role"] == "model" else "user"
        messages.append({"role": role, "content": msg["text"]})
    messages.append({"role": "user", "content": user_message})

    async with httpx.AsyncClient(timeout=timeout_sec) as http_client:
        for model in models:
            try:
                t0 = time.time()
                res = await http_client.post(
                    "https://api.openai.com/v1/chat/completions",
                    headers={
                        "Authorization": f"Bearer {api_key}",
                        "Content-Type": "application/json",
                    },
                    json={
                        "model": model,
                        "messages": messages,
                        "temperature": 0.3,
                        "max_tokens": 450,
                    },
                )
                res.raise_for_status()
                data = res.json()
                text = (data["choices"][0]["message"]["content"] or "").strip()
                if not text:
                    print(f"[{shop_id}] OpenAI ({model}) returned empty text")
                    continue
                print(f"[{shop_id}] OpenAI ({model}) responded in {time.time() - t0:.2f}s")
                return text
            except Exception as e:
                print(f"[{shop_id}] OpenAI ({model}) failed: {e}")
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
                    max_output_tokens=450,
                ),
            )
            if response.text:
                print(f"[{shop_id}] Gemini fallback ({model_name}) responded in {time.time() - t_call:.2f}s (total {time.time() - t0:.2f}s)")
                return response.text.strip()
        except Exception as e:
            print(f"[{shop_id}] Gemini fallback ({model_name}) failed after {time.time() - t0:.2f}s: {e}")
    return None


async def ask_shop_ai(config: dict, user_id: str, user_message: str) -> tuple[str, str | None, str | None]:
    t0 = time.time()
    shop_id = config["shop_id"]
    shop_name = config["shop_name"]
    session_key = (shop_id, user_id)
    booking_alert_to_admin: str | None = None
    handover_alert_to_admin: str | None = None
    clean_msg = user_message.strip()

    # =========================================================================
    # 0. FAST-PATH: customer confirmed -> commit to sheet now (await in _commit_booking)
    # =========================================================================
    if config.get("enable_booking") and config.get("apps_script_url"):
        if _looks_like_confirm(clean_msg) and session_key in PENDING_BOOKINGS:
            reply_text, booking_alert_to_admin = await _commit_booking(config, session_key, user_id)
            print(f"[{shop_id}] Fast-path booking handled in {time.time() - t0:.2f}s")
            return reply_text, booking_alert_to_admin, None

    # 1. ดึงข้อมูลความรู้ของร้านจาก RAM Cache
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
            "- เมื่อได้ข้อมูลครบแล้ว ให้ทวนรายละเอียดให้ลูกค้าตรวจสอบและแจ้งให้ลูกค้าพิมพ์คำว่า 'ยืนยัน'\n"
            "- ทุกครั้งที่ทวนรายละเอียดการจองครบแล้ว ให้แนบแท็ก JSON บรรทัดล่างสุดเสมอ:\n"
            '  [BOOKING_DRAFT:{"customer_name":"...","phone":"...","service_name":"...","booking_date":"...","booking_time":"...","note":"-"}]\n'
            "- หากลูกค้าเปลี่ยนใจหรือยกเลิกการจองคิว ให้ตอบรับอย่างสุภาพและแนบแท็ก [CANCEL_BOOKING] ไว้บรรทัดสุดท้าย"
        )
    else:
        booking_rule = "- ร้านนี้ยังไม่เปิดระบบจองคิวอัตโนมัติ หากลูกค้าต้องการจองคิวให้แจ้งแอดมินติดต่อกลับ และใส่แท็ก [HANDOVER:ลูกค้าต้องการจองคิว] ไว้บรรทัดสุดท้าย"

    pending_note = ""
    pending_booking = PENDING_BOOKINGS.get(session_key)
    if config.get("enable_booking") and pending_booking:
        pending_note = "\n" + (_MSG_PENDING_NOTE % {"data": json.dumps(pending_booking, ensure_ascii=False)})

    system_instruction = f"""คุณคือผู้ช่วยแอดมินอัจฉริยะของ '{shop_name}'
เวลาปัจจุบันคือ: {_get_thai_now_text()}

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
        if provider == "openai":
            if not openai_key:
                print(f"[{shop_id}] provider=openai skipped: OPENAI_API_KEY not set")
                continue
            raw_text = await _call_openai(
                api_key=openai_key,
                models=config.get("openai_models") or ["gpt-4o-mini"],
                system_instruction=system_instruction,
                history=history,
                user_message=user_message,
                shop_id=shop_id,
                timeout_sec=float(os.getenv("OPENAI_TIMEOUT", "10")),
            )
        elif provider == "groq":
            if not groq_key:
                print(f"[{shop_id}] provider=groq skipped: GROQ_API_KEY not set")
                continue
            raw_text = await _call_groq(
                groq_api_key=groq_key,
                system_instruction=system_instruction,
                history=history,
                user_message=user_message,
                shop_id=shop_id,
                timeout_sec=float(os.getenv("GROQ_TIMEOUT", "8")),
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
            print(f"[{shop_id}] unknown provider '{provider}' in AI_PROVIDER_ORDER, skipped")
            continue

        if raw_text:
            print(f"[{shop_id}] answered by {provider}")
            break

    if not raw_text:
        print(f"[{shop_id}] ALL PROVIDERS FAILED order={PROVIDER_ORDER} " f"openai={'yes' if openai_key else 'no'} groq={'yes' if groq_key else 'no'} " f"gemini={'yes' if config.get('ai_api_key') else 'no'}")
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
        PENDING_BOOKINGS.pop(session_key, None)
        raw_text = re.sub(r"\[CANCEL_BOOKING\]", "", raw_text, flags=re.IGNORECASE).strip()

    confirm_requested = False
    if "[BOOKING_CONFIRM]" in raw_text:
        confirm_requested = True
        has_booking_action = True
        raw_text = re.sub(r"\[BOOKING_CONFIRM\]", "", raw_text, flags=re.IGNORECASE).strip()

    draft_match = re.search(r"\[BOOKING_DRAFT:(\{.*?\})\]", raw_text, re.DOTALL)
    if draft_match:
        has_booking_action = True
        try:
            PENDING_BOOKINGS[session_key] = json.loads(draft_match.group(1))
        except Exception as parse_err:
            print(f"[{shop_id}] JSON parse error: {parse_err}")
    raw_text = re.sub(r"\[BOOKING_DRAFT:.*?\]", "", raw_text, flags=re.DOTALL).strip()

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
    raw_text = raw_text.replace("**", "").strip()

    if confirm_requested:
        commit_reply, commit_alert = await _commit_booking(config, session_key, user_id)
        print(f"[{shop_id}] AI-path booking commit in {time.time() - t0:.2f}s")
        return commit_reply, commit_alert, None

    reply_text = raw_text if raw_text else "ขออภัยค่ะ ระบบไม่สามารถประมวลผลคำตอบได้ในขณะนี้"
    return reply_text, booking_alert_to_admin, handover_alert_to_admin