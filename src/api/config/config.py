import os

from dotenv import load_dotenv

load_dotenv()

GOOGLE_CLIENT_ID = os.environ["GOOGLE_CLIENT_ID"]
AWS_REGION = os.environ["AWS_REGION"]
S3_BUCKET_NAME = os.environ["S3_BUCKET_NAME"]
DATABASE_URL = os.getenv(
    "DATABASE_URL", "postgresql://notinha:notinha@localhost:5432/notinha"
)
TAVILY_API_KEY = os.getenv("TAVILY_API_KEY")  # unset = skip the store logo search
REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379/0")
# Secure by default; set "false" only for local http (the frontend proxies /api, so Lax is first-party).
COOKIE_SECURE = os.getenv("COOKIE_SECURE", "true").lower() == "true"
