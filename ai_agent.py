import os
import re
import time
import json
import asyncio
from datetime import datetime, timezone, timedelta
from google import genai
from google.genai import types
from sheets_service import get_shop_knowledge, save_booking_to_sheets

# เก็บประวัติแชท, คิวรอยืนยัน และ Cache ข้อมูลร้านใน RAM เพื่อความเร็วสูงสุด
CHAT_SESSIONS: dict[tuple[str, str], object] = {}
PENDING_BOOKINGS: dict[tuple[str, str], dict] = {}
KNOWLEDGE_CACHE: dict[str, tuple[float, str]] = {}  # shop_id -> (expire_timestamp, text)
CACHE_TTL_SECONDS = 600  # จำข้อมูลร้านไว้ 10 นาที ไม่ต้องดึง Sheets ซ้ำทุกข้อความ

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
    fresh_text = await get_shop_knowledge(shop_id, apps_script_url)
    if fresh_text:
        KNOWLEDGE_CACHE[shop_id] = (now + CACHE_TTL_SECONDS, fresh_text)
    return fresh_text or ""

async def ask_shop_ai(config: dict, user_id: str, user_message: str) -> tuple[str, str | None, str | None]:
    shop_id = config["shop_id"]
    shop_name = config["shop_name"]
    session_key = (shop_id, user_id)
    booking_alert_to_admin: str | None = None
    handover_alert_to_admin: str | None = None
    clean_msg = user_message.strip()

    # =========================================================================
    # 0. FAST-PATH: ลูกค้าพิมพ์ "ยืนยัน" -> ตอบกลับทันทีและส่งบันทึก Sheets เบื้องหลัง
    # =========================================================================
    if config.get("enable_booking") and config.get("apps_script_url"):
        if clean_msg in ["ยืนยัน", "ยืนยันครับ", "ยืนยันค่ะ", "ยืนยันการจอง"] and session_key in PENDING_BOOKINGS:
            b = PENDING_BOOKINGS.pop(session_key)
            
            # สั่งบันทึกลง Google Sheets แบบ Background Task (ไม่ต้องให้ลูกค้ารอ)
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
            return reply_text, booking_alert_to_admin, None

    # 1. ดึงข้อมูลความรู้ของร้านจาก Cache ใน RAM (เร็ว 0.001 วิ)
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
            "- สำคัญมาก: ทุกครั้งที่ทวนรายละเอียดการจองครบแล้ว ให้แนบแท็ก JSON บรรทัดล่างสุดของคำตอบเสมอ:\n"
            '  [BOOKING_DRAFT:{"customer_name":"...","phone":"...","service_name":"...","booking_date":"...","booking_time":"...","note":"-"}]'
        )
    else:
        booking_rule = "- ร้านนี้ยังไม่เปิดระบบจองคิวอัตโนมัติ หากลูกค้าต้องการจองคิวให้แจ้งแอดมินติดต่อกลับ และใส่แท็ก [HANDOVER:ลูกค้าต้องการจองคิว] ไว้บรรทัดสุดท้าย"

    system_instruction = f"""คุณคือผู้ช่วยแอดมินอัจฉริยะของ '{shop_name}'
เวลาปัจจุบันคือ: {_get_thai_now_text()}

กฎการทำงาน:
1. ตอบคำถามลูกค้าด้วยภาษาไทยที่สุภาพ เป็นกันเอง กระชับ และเข้าใจง่าย
2. อ้างอิงข้อมูลจากฐานความรู้ของร้านด้านล่างนี้เป็นหลัก ห้ามแต่งราคาหรือโปรโมชันขึ้นมาเอง หากไม่มีข้อมูลหรือลูกค้าต้องการคุยกับแอดมินโดยตรง ให้แจ้งลูกค้าอย่างสุภาพและใส่แท็ก [HANDOVER:ระบุสาเหตุสั้นๆ] ไว้บรรทัดสุดท้าย
3. {booking_rule}

=== ข้อมูลร้านค้าและบริการ ===
{combined_knowledge}
"""

    # 3. เรียกใช้ Gemini (ปรับลด Delay และจำกัด Token เพื่อการตอบกลับที่รวดเร็ว)
    client = genai.Client(api_key=config["ai_api_key"])

    for model_name in config["models"]:
        for retry in range(3):
            try:
                chat = CHAT_SESSIONS.get(session_key)
                if chat is None or getattr(chat, "_model", None) != model_name:
                    chat = client.chats.create(
                        model=model_name,
                        config=types.GenerateContentConfig(
                            system_instruction=system_instruction,
                            temperature=0.3,
                            max_output_tokens=450,
                        ),
                    )
                    CHAT_SESSIONS[session_key] = chat

                response = await asyncio.to_thread(chat.send_message, user_message)
                raw_text = response.text.strip() if response.text else ""

                draft_match = re.search(r"\[BOOKING_DRAFT:(\{.*?\})\]", raw_text, re.DOTALL)
                if draft_match:
                    try:
                        PENDING_BOOKINGS[session_key] = json.loads(draft_match.group(1))
                    except Exception as parse_err:
                        print(f"[{shop_id}] JSON parse error: {parse_err}")
                    raw_text = re.sub(r"\[BOOKING_DRAFT:\{.*?\}\]", "", raw_text, flags=re.DOTALL).strip()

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

                reply_text = raw_text if raw_text else "ขออภัยค่ะ ระบบไม่สามารถประมวลผลคำตอบได้ในขณะนี้"
                return reply_text, booking_alert_to_admin, handover_alert_to_admin

            except Exception as e:
                print(f"[{shop_id}] Model {model_name} (try {retry + 1}/3) failed: {e}")
                if retry < 2:
                    await asyncio.sleep(0.5)
                else:
                    CHAT_SESSIONS.pop(session_key, None)

    return "ขออภัยค่ะ ขณะนี้ระบบ AI มีผู้ใช้งานหนาแน่นชั่วคราว รบกวนพิมพ์ข้อความใหม่อีกครั้งในสักครู่นะคะ 🙏", None, None