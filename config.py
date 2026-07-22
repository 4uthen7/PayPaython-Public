"""アプリケーション設定管理"""

import os
from dotenv import load_dotenv

load_dotenv()

# --- Discord ---
DISCORD_TOKEN = os.getenv("DISCORD_TOKEN")

PRODUCT_DISPLAY_CHANNEL_ID = int(os.getenv("PRODUCT_DISPLAY_CHANNEL_ID", "0"))
TICKET_CREATION_CHANNEL_ID = int(os.getenv("TICKET_CREATION_CHANNEL_ID", "0"))
TICKET_CATEGORY_ID = int(os.getenv("TICKET_CATEGORY_ID", "0"))

OWNER_USER_ID = int(os.getenv("OWNER_USER_ID", "0"))
ADMIN_ROLE_ID = int(os.getenv("ADMIN_ROLE_ID", "0"))

# --- PayPay ---
PAYPAY_API_KEY = os.getenv("PAYPAY_API_KEY")
PAYPAY_API_SECRET = os.getenv("PAYPAY_API_SECRET")
PAYPAY_MERCHANT_ID = os.getenv("PAYPAY_MERCHANT_ID")
PAYPAY_IS_PRODUCTION = os.getenv("PAYPAY_IS_PRODUCTION", "false").lower() == "true"

# PayPay API endpoints
PAYPAY_API_BASE = (
    "https://api.paypay.ne.jp" if PAYPAY_IS_PRODUCTION
    else "https://stg-api.paypay.ne.jp"
)

# --- Database ---
DATABASE_PATH = os.path.join(os.path.dirname(__file__), "shop.db")

# --- Turso (Cloud SQLite) ---
TURSO_URL = os.getenv("TURSO_URL")
TURSO_TOKEN = os.getenv("TURSO_TOKEN")
