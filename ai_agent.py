import os
import asyncio
from datetime import datetime, timezone, timedelta
from google import genai
from google.genai import types
from sheets_service import get_shop_knowledge, save_booking_to_sheets

# เก็บประวัติแชทแยกตาม (shop_id, user_id) เพื่อไม่ให้ร้านค้าปนกัน
CHAT_SESSIONS: dict[tuple[str, str], object] = {}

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

async def ask_shop_ai(config: dict, user_id: str, user_message: str) -> tuple[str, str | None, str | None]:
    shop_id = config["shop_id"]
    shop_name = config["shop_name"]
    booking_alert_to_admin: str | None = None
    handover_alert_to_admin: str | None = None

    # 1. ดึงข้อมูลความรู้ของร้าน (Static + Google Sheets Cache)
    knowledge_parts = []
    if config.get("static_knowledge"):
        knowledge_parts.append(config["static_knowledge"])
    if config.get("enable_sheets") and config.get("apps_script_url"):
        sheets_text = await get_shop_knowledge(shop_id, config["apps_script_url"])
        if sheets_text:
            knowledge_parts.append(sheets_text)

    combined_knowledge = "\n\n".join(knowledge_parts) if knowledge_parts else "ยังไม่มีข้อมูลร้านค้าเพิ่มเติม"

    # 2. สร้าง Tools ตาม Feature Flag ของแพ็กเกจ
    tools = []

    def request_human_admin(reason: str) -> str:
        """เรียกใช้ฟังก์ชันนี้เมื่อลูกค้าต้องการคุยกับแอดมิน/เจ้าของร้านโดยตรง หรือเป็นเคสด่วนที่ AI ตอบไม่ได้ (หากไม่มีเหตุผลให้ใส่ '-')"""
        nonlocal handover_alert_to_admin
        handover_alert_to_admin = (
            f"🔔 แจ้งเตือนส่งต่อแอดมิน [{shop_name}]\n"
            f"ลูกค้า: {user_id}\n"
            f"ข้อความล่าสุด: {user_message}\n"
            f"สาเหตุ: {reason}"
        )
        return "แจ้งแอดมินของร้านเรียบร้อยแล้ว กรุณารอเจ้าหน้าที่ติดต่อกลับสักครู่"

    tools.append(request_human_admin)

    if config.get("enable_booking") and config.get("apps_script_url"):
        def confirm_booking(
            customer_name: str,
            phone: str,
            service_name: str,
            booking_date: str,
            booking_time: str,
            note: str
        ) -> str:
            """บันทึกการจองคิวลงตารางร้านค้า เรียกใช้เมื่อได้ข้อมูลครบและลูกค้ายืนยันแล้วเท่านั้น (หากไม่มีหมายเหตุให้ใส่ '-')"""
            nonlocal booking_alert_to_admin
            ok = save_booking_to_sheets(
                apps_script_url=config["apps_script_url"],
                customer_name=customer_name,
                phone=phone,
                service_name=service_name,
                booking_date=booking_date,
                booking_time=booking_time,
                note=note,
                user_id=user_id,
            )
            if ok:
                booking_alert_to_admin = (
                    f"📅 มีรายการจองคิวใหม่ [{shop_name}]\n"
                    f"ชื่อลูกค้า: {customer_name}\n"
                    f"เบอร์โทร: {phone}\n"
                    f"บริการ: {service_name}\n"
                    f"วัน-เวลา: {booking_date} เวลา {booking_time}\n"
                    f"หมายเหตุ: {note}"
                )
                return "บันทึกคิวลงระบบเรียบร้อยแล้ว"
            return "ขออภัย ระบบบันทึกคิวขัดข้องชั่วคราว กรุณาแจ้งแอดมินตรวจสอบ"

        tools.append(confirm_booking)

    # 3. สร้าง System Instruction
    booking_rule = (
        "- หากลูกค้าต้องการจองคิว ให้สอบถาม ชื่อ, เบอร์โทร, บริการที่ต้องการ, วันที่ และเวลา ให้ครบถ้วน จากนั้นทวนรายละเอียดให้ลูกค้าพิมพ์คำว่า 'ยืนยัน' ก่อน จึงค่อยเรียกใช้เครื่องมือ confirm_booking (หากไม่มีหมายเหตุ ให้ส่งค่า '-' ในช่อง note)"
        if config.get("enable_booking")
        else "- ร้านนี้ยังไม่เปิดระบบจองคิวอัตโนมัติ หากลูกค้าต้องการจองคิวให้เรียกใช้ request_human_admin เพื่อส่งต่อให้แอดมินรับเรื่อง"
    )

    system_instruction = f"""คุณคือผู้ช่วยแอดมินอัจฉริยะของ '{shop_name}'
เวลาปัจจุบันคือ: {_get_thai_now_text()}

กฎการทำงาน:
1. ตอบคำถามลูกค้าด้วยภาษาไทยที่สุภาพ เป็นกันเอง กระชับ และเข้าใจง่าย
2. อ้างอิงข้อมูลจากฐานความรู้ของร้านด้านล่างนี้เป็นหลัก ห้ามแต่งราคาหรือโปรโมชันขึ้นมาเอง หากไม่มีข้อมูลให้แจ้งลูกค้าอย่างสุภาพและเรียกใช้ request_human_admin
3. {booking_rule}

=== ข้อมูลร้านค้าและบริการ ===
{combined_knowledge}
"""

    # 4. เรียกใช้ Gemini พร้อมระบบ Retry ในโมเดลเดิมและ Fallback Model
    client = genai.Client(api_key=config["ai_api_key"])
    session_key = (shop_id, user_id)

    for model_name in config["models"]:
        for retry in range(3):  # ลองซ้ำในโมเดลเดิมสูงสุด 3 ครั้งเพื่อรักษา Chat Session
            try:
                chat = CHAT_SESSIONS.get(session_key)
                if chat is None or getattr(chat, "_model", None) != model_name:
                    chat = client.chats.create(
                        model=model_name,
                        config=types.GenerateContentConfig(
                            system_instruction=system_instruction,
                            tools=tools,
                            temperature=0.3,
                        ),
                    )
                    CHAT_SESSIONS[session_key] = chat

                response = await asyncio.to_thread(chat.send_message, user_message)
                reply_text = response.text.strip() if response.text else "ขออภัยครับ ระบบไม่สามารถประมวลผลคำตอบได้ในขณะนี้"
                return reply_text, booking_alert_to_admin, handover_alert_to_admin

            except Exception as e:
                print(f"[{shop_id}] Model {model_name} (try {retry + 1}/3) failed: {e}")
                if retry < 2:
                    await asyncio.sleep(1.5)  # รอ 1.5 วินาทีแล้วยิงซ้ำโดยไม่ลบ Session
                else:
                    CHAT_SESSIONS.pop(session_key, None)

    return "ขออภัยค่ะ ขณะนี้ระบบ AI มีผู้ใช้งานหนาแน่นชั่วคราว รบกวนพิมพ์ข้อความใหม่อีกครั้งในสักครู่นะคะ 🙏", None, None