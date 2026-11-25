import time
import httpx

# แยก Cache ตาม shop_id เพื่อไม่ให้ข้อมูลแต่ละร้านปนกัน
_schedule_cache: dict[str, dict] = {}
CACHE_TTL = 600  # จำข้อมูลไว้ 10 นาที

async def get_shop_knowledge(shop_id: str, apps_script_url: str, fallback_text: str = "") -> str:
    if not apps_script_url:
        return fallback_text or "ยังไม่มีข้อมูลร้านค้า กรุณาแจ้งลูกค้าว่ารอแอดมินตรวจสอบ"

    now = time.time()
    cached = _schedule_cache.get(shop_id)
    if cached and (now - cached["timestamp"] < CACHE_TTL):
        return cached["text"]

    try:
        async with httpx.AsyncClient(timeout=10.0, follow_redirects=True) as client:
            resp = await client.get(apps_script_url)
            if resp.status_code == 200 and resp.text.strip():
                _schedule_cache[shop_id] = {"text": resp.text, "timestamp": now}
                return resp.text
    except Exception as e:
        print(f"[{shop_id}] Fetch Sheet Error: {e}")

    return cached["text"] if cached else fallback_text

async def save_appointment(apps_script_url: str, customer_name: str, phone: str, preferred_time: str, note: str = "-") -> bool:
    if not apps_script_url:
        return False
    payload = {
        "customer_name": customer_name,
        "phone": phone,
        "preferred_time": preferred_time,
        "note": note
    }
    try:
        async with httpx.AsyncClient(timeout=10.0, follow_redirects=True) as client:
            resp = await client.post(apps_script_url, json=payload)
            return resp.status_code == 200 and "SUCCESS" in resp.text
    except Exception as e:
        print(f"Save Appointment Error: {e}")
        return False