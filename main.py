from fastapi import FastAPI, Request, HTTPException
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
from config import get_shop_config
from ai_agent import ask_shop_ai, clear_knowledge_cache

app = FastAPI(title="Multi-Tenant AI Chatbot Engine")

@app.get("/")
async def health_check():
    return {"status": "ok", "service": "AI Chatbot Template Running"}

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
                alert_msg = booking_alert if isinstance(booking_alert, str) else (
                    f"📅 [{config['shop_name']}] มีรายการนัดหมายใหม่!\n"
                    f"• ชื่อลูกค้า: {booking_alert.get('name', '-')}\n"
                    f"• เบอร์โทร: {booking_alert.get('phone', '-')}\n"
                    f"• วัน-เวลาที่ขอ: {booking_alert.get('time', '-')}\n"
                    f"• หมายเหตุ: {booking_alert.get('note', '-')}\n"
                    f"กรุณาตรวจสอบใน Google Sheets เพื่อยืนยันคิวครับ"
                )
                for admin_id in config["admin_ids"]:
                    try:
                        await line_bot_api.push_message(
                            PushMessageRequest(to=admin_id, messages=[TextMessage(text=alert_msg)])
                        )
                    except Exception as e:
                        print(f"Push booking alert failed: {e}")

            # แจ้งเตือนแอดมินเมื่อบอทส่งต่อเคส
            if handover_alert and config["admin_ids"]:
                handover_msg = (
                    f"🙋‍♂️ [{config['shop_name']}] ลูกค้าขอติดต่อเจ้าหน้าที่\n"
                    f"ข้อความล่าสุด: \"{user_text}\"\n"
                    f"กรุณาเข้าตอบแชตลูกค้าใน LINE OA ครับ"
                )
                for admin_id in config["admin_ids"]:
                    try:
                        await line_bot_api.push_message(
                            PushMessageRequest(to=admin_id, messages=[TextMessage(text=handover_msg)])
                        )
                    except Exception as e:
                        print(f"Push handover alert failed: {e}")

    return "OK"