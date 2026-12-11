import os

# ================= CORE CREDENTIALS =================
API_ID = int(os.getenv("API_ID", "12345678"))
API_HASH = os.getenv("API_HASH", "your_api_hash_here")
BOT_TOKEN = os.getenv("BOT_TOKEN", "your_bot_token_here")
ADMIN_IDS = [int(x) for x in os.getenv("ADMIN_IDS", "123456789").split(",") if x.strip()]

# Primary + Secondary Auto-Overflow MongoDB (512MB Limit Bypass)
MONGO_URI = os.getenv("MONGO_URI", "mongodb+srv://user:pass@cluster.mongodb.net/?retryWrites=true&w=majority")
MONGO_OVERFLOW_URI = os.getenv("MONGO_OVERFLOW_URI", "").strip()
DB_NAME = os.getenv("DB_NAME", "rwa_hybrid_pro_v3")
OVERFLOW_THRESHOLD_MB = float(os.getenv("OVERFLOW_THRESHOLD_MB", "420"))

# Web Admin Panel & Render Config
PORT = int(os.getenv("PORT", "10000"))
PUBLIC_URL = os.getenv("PUBLIC_URL", "").rstrip("/")
ADMIN_PIN = os.getenv("ADMIN_PIN", "123456")
JWT_SECRET = os.getenv("JWT_SECRET", "rwa_ultra_secret_key_change_me")

# Anti-Block & Circuit Breaker Defaults
API_CONCURRENCY = 1
REQ_DELAY_MIN = 1.4
REQ_DELAY_MAX = 2.6
RETRY_BACKOFF = [4, 10, 22]
CIRCUIT_BREAKER_THRESHOLD = 4
CIRCUIT_BREAKER_COOLDOWN_SEC = 600  # 10 min cooldown on repeated 403/429

# Local Temp Exports on Render
EXPORT_TMP_DIR = os.path.abspath("tmp_exports")
os.makedirs(EXPORT_TMP_DIR, exist_ok=True)

DEFAULT_CAPTION = (
    "**Batch Name:** {batch_name}\n"
    "**Subject:** {subject_name}\n"
    "**Topic:** {chapter_name}\n"
    "**Class Number:** {class_no}\n"
    "**Title:** {title}\n"
    "**Size:** {size}\n"
    "**Pages/Duration:** {extra_meta}\n"
    "**Type:** {file_type}"
)
