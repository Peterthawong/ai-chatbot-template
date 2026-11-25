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
CACHE_TTL_SECONDS = 900  # จำข้อมูลร้านไว้ 15 นาที

GROQ_FALLBACK_MODELS = [
    "openai/gpt-oss-120b",
    "llama-3.3-70b-versatile",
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
    now = time.time()
    cached = KNOWLEDGE_CACHE.get(shop_id)
    if cached and cached[0] > now:
        return cached[1]
    try:
        fresh_text = await asyncio.wait_for(
            get_shop_knowledge(shop_id, apps_script_url),
            timeout=6.0
        )
        if fresh_text:
            KNOWLEDGE_CACHE[shop_id] = (now + CACHE_TTL_SECONDS, fresh_text)
            return fresh_text
    except Exception as e:
        print(f"[{shop_id}] Sheets fetch timeout/error: {e}")
    return cached[1] if cached else ""

async def _call_groq(
    groq_api_key: str,
    system_instruction: str,
    history: list[dict[str, str]],
    user_message: str,
    shop_id: str,
    timeout_sec: float = 10.0,
) -> str | None:
    messages = [{"role": "system", "content": system_instruction}]
    for msg in history:
        role = "assistant" if msg["role"] == "model" else "user"
        messages.append({"role": role, "content": msg["text"]})
    messages.append({"role": "user", "content": user_message})

    async with httpx.AsyncClient(timeout=timeout_sec) as http_client:
        for model in GROQ_FALLBACK_MODELS:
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

async def _call_gemini(
    config: dict,
    system_instruction: str,
    history: list[dict[str, str]],
    user_message: str,
    shop_id: str,
    t0: float,
    timeout_ms: int = 3500,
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
                print(f"[{shop_id}] Gemini ({model_name}) responded in {time.time() - t_call:.2f}s (total {time.time() - t0:.2f}s)")
                return response.text.strip()
        except Exception as e:
            print(f"[{shop_id}] Gemini ({model_name}) failed after {time.time() - t0:.2f}s: {e}")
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
    # 0. FAST-PATH: ลูกค้าพิมพ์ "ยืนยัน" -> ตอบกลับทันทีใน < 0.1 วินาที
    # =========================================================================
    if config.get("enable_booking") and config.get("apps_script_url"):
        if clean_msg in ["ยืนยัน", "ยืนยันครับ", "ยืนยันค่ะ", "ยืนยันการจอง"] and session_key in PENDING_BOOKINGS:
            b = PENDING_BOOKINGS.pop(session_key)
            asyncio.create_task(
                asyncio.to_thread(
                    save_booking_to_sheets,
                    apps_script_url=config["apps_script_url"],
                    customer_name=b.get("customer_name", "-"),
                    phone=b.get("phone", "-"),
                    service_name=b.get("service_name", "-"),
                    booking_date=b.get("booking_date", "-"),
                    booking_time=b.get("booking_time", "-"),
                    note=b.get("note", "-"),
                    user_id=user_id,
                )
            )
            booking_alert_to_admin = (
                f"📅 มีรายการจองคิวใหม่ [{shop_name}]\n"
                f"ชื่อลูกค้า: {b.get('customer_name')}\n"
                f"เบอร์โทร: {b.get('phone')}\n"
                f"บริการ: {b.get('service_name')}\n"
                f"วัน-เวลา: {b.get('booking_date')} เวลา {b.get('booking_time')}\n"
                f"หมายเหตุ: {b.get('note', '-')}"
            )
            reply_text = (
                f"✅ บันทึกการจองคิวเรียบร้อยแล้วค่ะ!\n\n"
                f"• ชื่อผู้จอง: {b.get('customer_name')}\n"
                f"• เบอร์โทร: {b.get('phone')}\n"
                f"• บริการ: {b.get('service_name')}\n"
                f"• วันที่: {b.get('booking_date')}\n"
                f"• เวลา: {b.get('booking_time')}\n\n"
                f"ขอบคุณที่ใช้บริการ '{shop_name}' ค่ะ 🙏"
            )
            print(f"[{shop_id}] Fast-path booking done in {time.time() - t0:.2f}s")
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

    system_instruction = f"""คุณคือผู้ช่วยแอดมินอัจฉริยะของ '{shop_name}'
เวลาปัจจุบันคือ: {_get_thai_now_text()}

กฎการทำงาน:
1. ตอบคำถามลูกค้าด้วยภาษาไทยที่สุภาพ เป็นกันเอง กระชับ และเข้าใจง่าย (ห้ามใช้ตัวหนา ** ในข้อความตอบกลับ)
2. อ้างอิงข้อมูลจากฐานความรู้ของร้านด้านล่างนี้เป็นหลัก ห้ามแต่งราคาหรือโปรโมชันขึ้นมาเอง หากไม่มีข้อมูลหรือลูกค้าต้องการคุยกับแอดมินโดยตรง ให้แจ้งลูกค้าอย่างสุภาพและใส่แท็ก [HANDOVER:ระบุสาเหตุสั้นๆ] ไว้บรรทัดสุดท้าย
3. {booking_rule}

=== ข้อมูลร้านค้าและบริการ ===
{combined_knowledge}
"""

    history = CHAT_HISTORIES.get(session_key, [])
    raw_text: str | None = None

    demo_fast_mode = str(config.get("demo_fast_mode") or os.getenv("DEMO_FAST_MODE", "")).strip().lower() in ("1", "true", "yes", "on")
    groq_key = config.get("groq_api_key") or os.getenv("GROQ_API_KEY", "").strip()

    # 3. เลือกลำดับการยิงตามโหมด (Demo Mode: Groq นำ -> Gemini สำรอง | ปกติ: Gemini นำ -> Groq สำรอง)
    if demo_fast_mode:
        if groq_key:
            raw_text = await _call_groq(
                groq_api_key=groq_key,
                system_instruction=system_instruction,
                history=history,
                user_message=user_message,
                shop_id=shop_id,
                timeout_sec=8.0,
            )
        if not raw_text:
            raw_text = await _call_gemini(
                config=config,
                system_instruction=system_instruction,
                history=history,
                user_message=user_message,
                shop_id=shop_id,
                t0=t0,
                timeout_ms=6000,
            )
    else:
        raw_text = await _call_gemini(
            config=config,
            system_instruction=system_instruction,
            history=history,
            user_message=user_message,
            shop_id=shop_id,
            t0=t0,
            timeout_ms=3500,
        )
        if not raw_text and groq_key:
            raw_text = await _call_groq(
                groq_api_key=groq_key,
                system_instruction=system_instruction,
                history=history,
                user_message=user_message,
                shop_id=shop_id,
                timeout_sec=10.0,
            )

    if not raw_text:
        return "ขออภัยค่ะ ขณะนี้ระบบ AI มีผู้ใช้งานหนาแน่นชั่วคราว รบกวนพิมพ์ข้อความใหม่อีกครั้งในสักครู่นะคะ 🙏", None, None

    # 4. บันทึกประวัติแชท (เก็บสูงสุด 8 ข้อความล่าสุด) และประมวลผลแท็กคำสั่ง
    new_history = history + [
        {"role": "user", "text": user_message},
        {"role": "model", "text": raw_text},
    ]
    CHAT_HISTORIES[session_key] = new_history[-8:]

    if "[CANCEL_BOOKING]" in raw_text:
        PENDING_BOOKINGS.pop(session_key, None)
        raw_text = re.sub(r"\[CANCEL_BOOKING\]", "", raw_text, flags=re.IGNORECASE).strip()

    draft_match = re.search(r"\[BOOKING_DRAFT:(\{.*?\})\]", raw_text, re.DOTALL)
    if draft_match:
        try:
            PENDING_BOOKINGS[session_key] = json.loads(draft_match.group(1))
        except Exception as parse_err:
            print(f"[{shop_id}] JSON parse error: {parse_err}")
    raw_text = re.sub(r"\[BOOKING_DRAFT:.*?\]", "", raw_text, flags=re.DOTALL).strip()

    handover_match = re.search(r"\[HANDOVER:(.*?)\]", raw_text, re.DOTALL)
    if handover_match:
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

    reply_text = raw_text if raw_text else "ขออภัยค่ะ ระบบไม่สามารถประมวลผลคำตอบได้ในขณะนี้"
    return reply_text, booking_alert_to_admin, handover_alert_to_admin