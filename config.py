import os
from dotenv import load_dotenv
from fastapi import HTTPException

load_dotenv()


def _to_bool(val: str | None, default: bool = False) -> bool:
    if val is None:
        return default
    return val.strip().lower() in ("true", "1", "yes", "on")


def _first_env(*names: str) -> str:
    """Return first non-empty stripped env value; whitespace-only counts as empty."""
    for name in names:
        value = (os.getenv(name) or "").strip()
        if value:
            return value
    return ""


def get_shop_config(shop_id: str) -> dict:
    prefix = shop_id.strip().upper()
    line_token = _first_env(f"{prefix}_LINE_CHANNEL_ACCESS_TOKEN", f"{prefix}_LINE_TOKEN")
    line_secret = _first_env(f"{prefix}_LINE_CHANNEL_SECRET", f"{prefix}_LINE_SECRET")

    if not line_token or not line_secret:
        raise HTTPException(status_code=404, detail=f"Shop '{shop_id}' not configured")

    # 1. ตัวหลัก: OpenAI GPT
    openai_api_key = _first_env(f"{prefix}_OPENAI_API_KEY", "OPENAI_API_KEY")
    openai_models_raw = os.getenv("OPENAI_MODELS", "gpt-4o-mini")
    openai_models = [m.strip() for m in openai_models_raw.split(",") if m.strip()]

    # 2. สำรองด่านที่ 1: Groq
    groq_api_key = _first_env(f"{prefix}_GROQ_API_KEY", "GROQ_API_KEY")

    # 3. สำรองด่านที่ 2: Gemini
    ai_api_key = _first_env(f"{prefix}_GEMINI_API_KEY", "GLOBAL_GEMINI_API_KEY")
    models_raw = os.getenv("GEMINI_MODELS", "gemini-2.5-flash-lite,gemini-2.5-flash")
    models_list = [m.strip() for m in models_raw.split(",") if m.strip()]

    return {
        "shop_id": shop_id.lower(),
        "shop_name": os.getenv(f"{prefix}_SHOP_NAME", shop_id),
        "line_token": line_token,
        "line_secret": line_secret,
        "openai_api_key": openai_api_key,
        "openai_models": openai_models,
        "groq_api_key": groq_api_key,
        "ai_api_key": ai_api_key,
        "models": models_list,
        "apps_script_url": _first_env(f"{prefix}_APPS_SCRIPT_URL"),
        "static_knowledge": os.getenv(f"{prefix}_STATIC_KNOWLEDGE", ""),
        "admin_ids": [uid.strip() for uid in os.getenv(f"{prefix}_ADMIN_IDS", "").split(",") if uid.strip()],

        # Feature Flags ตามแพ็กเกจ (4,900 / 7,900 / 11,900)
        "enable_sheets": _to_bool(os.getenv(f"{prefix}_ENABLE_SHEETS"), True),
        "enable_booking": _to_bool(os.getenv(f"{prefix}_ENABLE_BOOKING"), False),
    }