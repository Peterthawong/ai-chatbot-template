import time
import json
import httpx

_KNOWLEDGE_CACHE: dict[str, tuple[float, str]] = {}
CACHE_TTL_SECONDS = 300


async def get_shop_knowledge(shop_id: str, apps_script_url: str) -> str:
    if not apps_script_url:
        return ""

    now = time.time()
    cached = _KNOWLEDGE_CACHE.get(shop_id)
    if cached and (now - cached[0]) < CACHE_TTL_SECONDS:
        return cached[1]

    try:
        async with httpx.AsyncClient(timeout=15.0, follow_redirects=True) as client:
            resp = await client.get(apps_script_url, params={"shop_id": shop_id})
            resp.raise_for_status()
            raw_text = resp.text.strip()

            if raw_text.startswith("{") or raw_text.startswith("["):
                data = json.loads(raw_text)
                if isinstance(data, dict):
                    if "shops" in data and isinstance(data["shops"], dict) and shop_id in data["shops"]:
                        shop_data = data["shops"][shop_id]
                        text = str(shop_data.get("knowledge") or shop_data.get("text") or json.dumps(shop_data, ensure_ascii=False, indent=2))
                    else:
                        text = str(data.get("knowledge") or data.get("text") or json.dumps(data, ensure_ascii=False, indent=2))
                else:
                    text = json.dumps(data, ensure_ascii=False, indent=2)
            else:
                text = raw_text

            if text:
                _KNOWLEDGE_CACHE[shop_id] = (now, text)
            return text
    except Exception as e:
        print(f"[{shop_id}] Error fetching sheets knowledge: {e}")
        return cached[1] if cached else ""


def save_booking_to_sheets(
    apps_script_url: str,
    customer_name: str,
    phone: str,
    service_name: str,
    booking_date: str,
    booking_time: str,
    note: str,
    user_id: str,
    shop_id: str = "",
    shop_name: str = "",
) -> bool:
    if not apps_script_url:
        return False

    payload = {
        "action": "book",
        "shop_id": shop_id,
        "shop_name": shop_name,
        "customer_name": customer_name,
        "patient_name": customer_name,
        "phone": phone,
        "service": service_name,
        "service_name": service_name,
        "date": booking_date,
        "booking_date": booking_date,
        "time": booking_time,
        "preferred_time": booking_time,
        "note": note,
        "user_id": user_id,
    }

    try:
        with httpx.Client(timeout=15.0, follow_redirects=True) as client:
            resp = client.post(apps_script_url, json=payload)
            if resp.status_code not in (200, 201):
                print(f"[{shop_id}] Unexpected sheets response status: {resp.status_code}")
                return False
            try:
                body = resp.json()
                if isinstance(body, dict) and body.get("ok") is False:
                    print(f"[{shop_id}] Sheets script rejected booking: {body}")
                    return False
            except Exception:
                pass
            return True
    except Exception as e:
        print(f"[{shop_id}] Error saving booking to sheets: {e}")
        return False