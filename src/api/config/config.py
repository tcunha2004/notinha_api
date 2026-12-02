import os

from dotenv import load_dotenv

load_dotenv()

GOOGLE_CLIENT_ID = os.environ["GOOGLE_CLIENT_ID"]
REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379/0")
# Secure by default; set "false" only for local http (the frontend proxies /api, so Lax is first-party).
COOKIE_SECURE = os.getenv("COOKIE_SECURE", "true").lower() == "true"
