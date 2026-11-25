import time
import asyncio
from datetime import datetime, timezone, timedelta
from google import genai
from google.genai import types
from sheets_service import get_shop_knowledge, save_appointment

# แยกประวัติแชทตาม shop_id + user_id
chat_histories: dict[str, list] = {}

THAI_DAYS = ["วันจันทร์", "วันอังคาร", "วันพุธ", "วันพฤหัสบดี", "วันศุกร์", "วันเสาร์", "วันอาทิตย์"]
THAI_MONTHS = [
    "", "มกราคม", "กุมภาพันธ์", "มีนาคม", "เมษายน", "พฤษภาคม", "มิถุนายน",
    "กรกฎาคม", "สิงหาคม", "กันยายน", "ตุลาคม", "พฤศจิกายน", "ธันวาคม"
]

def get_thai_now_str() -> str:
    tz_bkk = timezone(timedelta(hours=7))
    now = datetime.now(tz_bkk)
    return f"{THAI_DAYS[now.weekday()]}ที่ {now.day} {THAI_MONTHS[now.month]} พ.ศ. {now.year + 543} เวลา {now.strftime('%H:%M')} น."

async def ask_shop_ai(config: dict, user_id: str, user_message: str) -> tuple[str, dict | None, bool]:
    """
    คืนค่า 3 อย่าง: (ข้อความตอบลูกค้า, ข้อมูลแจ้งเตือนจองคิว, สถานะขอส่งต่อแอดมิน)
    """
    shop_id = config["shop_id"]
    script_url = config["apps_script_url"] if config["enable_sheets"] else ""
    shop_knowledge = await get_shop_knowledge(shop_id, script_url, config["static_knowledge"])
    current_thai_time = get_thai_now_str()

    booking_alert = None
    handover_alert = False
    loop = asyncio.get_running_loop()

    # Tool 1: จองคิว (เปิดใช้เฉพาะแพ็กเกจ 11,900)
    def book_queue(customer_name: str, phone_number: str, preferred_time: str, note: str = "-") -> str:
        """บันทึกข้อมูลการจองคิว/นัดหมายลงตารางหลังจากลูกค้ายืนยันข้อมูลครบถ้วนแล้ว โดย preferred_time ต้องระบุเป็น วัน วันที่ เดือน ปี พ.ศ. และเวลาให้ชัดเจน"""
        nonlocal booking_alert
        future = asyncio.run_coroutine_threadsafe(
            save_appointment(script_url, customer_name, phone_number, preferred_time, note),
            loop
        )
        success = future.result(timeout=12)
        if success:
            booking_alert = {"name": customer_name, "phone": phone_number, "time": preferred_time, "note": note}
            return f"บันทึกและยืนยันคิวเรียบร้อย: ชื่อ {customer_name}, เบอร์ {phone_number}, วัน-เวลา {preferred_time}"
        return "ระบบบันทึกขัดข้องชั่วคราว กรุณาแจ้งลูกค้าให้ติดต่อทางโทรศัพท์"

    # Tool 2: ส่งต่อแอดมิน (มีทุกแพ็กเกจ)
    def request_human_admin(reason: str) -> str:
        """เรียกใช้ฟังก์ชันนี้เมื่อลูกค้าต้องการคุยกับเจ้าหน้าที่/แอดมินโดยตรง หรือถามเรื่องที่ไม่มีในข้อมูลร้านค้า"""
        nonlocal handover_alert
        handover_alert = True
        return "แจ้งเตือนแอดมินเรียบร้อยแล้ว"

    tools_list = [request_human_admin]
    booking_rules = ""

    if config["enable_booking"]:
        tools_list.append(book_queue)
        booking_rules = """
ขั้นตอนการจองคิวและการยืนยัน:
1. สอบถามข้อมูลให้ครบ 3 อย่าง: (1) ชื่อ-นามสกุล (2) เบอร์โทรศัพท์ติดต่อกลับ (3) วันและเวลาที่สะดวก
2. อ้างอิงจาก "วันและเวลาปัจจุบันของประเทศไทย" เพื่อแปลงวันนัดหมาย (เช่น "พรุ่งนี้", "วันศุกร์นี้") เป็นรูปแบบเต็มเสมอ เช่น "วันศุกร์ที่ 27 พฤศจิกายน 2569 เวลา 18:00 น." และเช็กเวลาเปิดทำการ
3. เมื่อได้ข้อมูลครบแล้ว **อย่าเพิ่งเรียกฟังก์ชันบันทึกทันที** ให้สรุปรายละเอียดให้ลูกค้าตรวจสอบก่อน และขอให้พิมพ์ 'ยืนยัน' กลับมาอีกครั้ง
4. ทันทีที่ลูกค้าตอบตกลงหรือพิมพ์ 'ยืนยัน' ให้เรียกฟังก์ชัน book_queue เพื่อบันทึกลงระบบทันที"""

    system_instruction = f"""คุณคือผู้ช่วยแอดมินประจำร้าน "{config['shop_name']}" ตอบแชตลูกค้าผ่าน LINE อย่างสุภาพ อบอุ่น กระชับ และเป็นมืออาชีพ

วันและเวลาปัจจุบันของประเทศไทย:
{current_thai_time}

ข้อมูลร้านค้า กฎระเบียบ และบริการทั้งหมด:
{shop_knowledge}

กฎการทำงานสำคัญ:
1. ตอบคำถามโดยอ้างอิงจากข้อมูลร้านค้าด้านบนอย่างเคร่งครัด ห้ามแต่งเรื่องหรือประเมินราคาเองเด็ดขาด
2. หากเป็นธุรกิจคลินิกหรือสุขภาพ ห้ามวินิจฉัยโรคหรือแนะนำยาเด็ดขาด ให้แนะนำเข้ามาพบแพทย์ที่คลินิก
3. หากลูกค้าถามนอกเหนือจากข้อมูลที่มี หรือขอคุยกับเจ้าหน้าที่ ให้เรียกใช้ฟังก์ชัน request_human_admin และแจ้งลูกค้าอย่างสุภาพว่ากำลังส่งเรื่องให้แอดมินเข้ามาดูแลต่อ
{booking_rules}"""

    session_key = f"{shop_id}:{user_id}"
    if session_key not in chat_histories:
        chat_histories[session_key] = []

    client = genai.Client(api_key=config["ai_api_key"])
    gen_config = types.GenerateContentConfig(
        system_instruction=system_instruction,
        tools=tools_list,
        temperature=0.3
    )

    response = None
    last_error = None

    for idx, model_name in enumerate(config["models"]):
        try:
            chat = client.chats.create(
                model=model_name,
                history=chat_histories[session_key],
                config=gen_config
            )
            response = await asyncio.to_thread(chat.send_message, user_message)
            chat_histories[session_key] = chat.get_history()[-10:]
            break
        except Exception as e:
            last_error = e
            print(f"[{shop_id}] Attempt {idx+1} ({model_name}) failed: {e}")
            await asyncio.sleep(0.5)

    if response is None:
        raise last_error

    reply_text = response.text or "รับเรื่องเรียบร้อยครับ หากมีข้อมูลสอบถามเพิ่มเติมแจ้งได้เลยนะครับ"
    return reply_text, booking_alert, handover_alert