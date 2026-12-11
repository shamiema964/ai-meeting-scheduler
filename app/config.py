import os
from dotenv import load_dotenv

load_dotenv()

ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "")
LLM_MODEL = os.getenv("LLM_MODEL", "claude-sonnet-5-5")

INPUT_COST_PER_MTOK = float(os.getenv("INPUT_COST_PER_MTOK", "3.0"))
OUTPUT_COST_PER_MTOK = float(os.getenv("OUTPUT_COST_PER_MTOK", "15.0"))
MARKUP = float(os.getenv("MARKUP", "0.5"))
FREE_CREDIT_USD = float(os.getenv("FREE_CREDIT_USD", "0.5"))
ADMIN_KEY = os.getenv("ADMIN_KEY", "change-me")

TIMEZONE = os.getenv("TIMEZONE", "Asia/Karachi")
WORK_START = int(os.getenv("WORK_START", "9"))
WORK_END = int(os.getenv("WORK_END", "17"))
SLOT_MINUTES = int(os.getenv("SLOT_MINUTES", "30"))
OFF_DAYS = [int(x) for x in os.getenv("OFF_DAYS", "5,6").split(",") if x.strip() != ""]
CALENDAR_ID = os.getenv("GOOGLE_CALENDAR_ID", "primary")
CREDENTIALS_FILE = os.getenv("CREDENTIALS_FILE", "credentials.json")
TOKEN_FILE = os.getenv("TOKEN_FILE", "token.json")

SMTP_HOST = os.getenv("SMTP_HOST", "")
SMTP_PORT = int(os.getenv("SMTP_PORT", "587"))
SMTP_USER = os.getenv("SMTP_USER", "")
SMTP_PASSWORD = os.getenv("SMTP_PASSWORD", "")
SMTP_FROM = os.getenv("SMTP_FROM", "") or os.getenv("SMTP_USER", "")

DB_PATH = os.getenv("DB_PATH", "data.db")


# ---- token limits ----
MAX_USER_MESSAGE_CHARS = int(os.getenv("MAX_USER_MESSAGE_CHARS", "500"))
MAX_OUTPUT_TOKENS = int(os.getenv("MAX_OUTPUT_TOKENS", "600"))
MAX_TOKENS_PER_MESSAGE = int(os.getenv("MAX_TOKENS_PER_MESSAGE", "6000"))
MAX_TOKENS_PER_CHAT = int(os.getenv("MAX_TOKENS_PER_CHAT", "40000"))