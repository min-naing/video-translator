import os

from dotenv import load_dotenv

load_dotenv()

TELEGRAM_TOKEN = os.environ["TELEGRAM_TOKEN"]
GROQ_API_KEY = os.environ["GROQ_API_KEY"]
GEMINI_API_KEY = os.environ["GEMINI_API_KEY"]

# Set automatically on Render; leave empty locally to run polling mode
WEBHOOK_URL = os.environ.get("RENDER_EXTERNAL_URL", "").rstrip("/")

# Optional: comma-separated Telegram user IDs (e.g. "123456789,987654321")
_raw_ids = os.environ.get("ALLOWED_USER_IDS", "")
ALLOWED_USER_IDS = {int(uid.strip()) for uid in _raw_ids.split(",") if uid.strip()}
