import logging
import time
import json
import os
import httpx

logger = logging.getLogger(__name__)

async def get_shop_knowledge(shop_id: str, apps_script_url: str, raise_on_error: bool = False) -> str:
    # Fresh fetch every call; single-layer cache lives in ai_agent.py
    if not apps_script_url:
        return ""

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

            return text
    except Exception as e:
        logger.error(f"[{shop_id}] Error fetching sheets knowledge: {type(e).__name__}: {e}")
        if raise_on_error:
            raise
        return ""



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
    booking_uid: str = "",
) -> bool:
    if not apps_script_url:
        return False

    payload = {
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
    if booking_uid:
        payload["booking_uid"] = booking_uid
    _secret = os.environ.get("APPS_SCRIPT_SECRET", "")
    if _secret:
        payload["secret"] = _secret

    try:
        with httpx.Client(timeout=15.0, follow_redirects=True) as client:
            resp = client.post(apps_script_url, json=payload)
            body = (resp.text or "").strip()
            if resp.status_code not in (200, 201):
                logger.warning(
                    f"[{shop_id}] Unexpected sheets response status: {resp.status_code} body={body[:40]!r}"
                )
                return False
            if body != "SUCCESS":
                logger.warning(f"[{shop_id}] Sheets script rejected booking: body={body[:40]!r}")
                return False
            return True
    except Exception as e:
        logger.error(f"[{shop_id}] Error saving booking to sheets: {e}")
        return False



def cancel_booking_in_sheets(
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
    booking_uid: str = "",
) -> bool:
    """Ask the Apps Script to cancel the matching sheet row.

    Sends action=cancel plus the same identity fields used when booking, so the
    script can find the row. Returns False when the script is missing, rejects
    the request, or does not answer exactly SUCCESS. Callers must treat False as
    "the row may still exist in the sheet" and tell the admin to remove it by
    hand.
    """
    if not apps_script_url:
        return False

    payload = {
        "action": "cancel",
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
    if booking_uid:
        payload["booking_uid"] = booking_uid
    _secret = os.environ.get("APPS_SCRIPT_SECRET", "")
    if _secret:
        payload["secret"] = _secret

    try:
        with httpx.Client(timeout=15.0, follow_redirects=True) as client:
            resp = client.post(apps_script_url, json=payload)
            body = (resp.text or "").strip()
            if resp.status_code not in (200, 201):
                logger.warning(
                    f"[{shop_id}] Unexpected sheets cancel status: {resp.status_code} body={body[:40]!r}"
                )
                return False
            if body != "SUCCESS":
                logger.warning(f"[{shop_id}] Sheets script rejected cancel: body={body[:40]!r}")
                return False
            return True
    except Exception as e:
        logger.error(f"[{shop_id}] Error cancelling booking in sheets: {e}")
        return False
