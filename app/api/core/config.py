"""Central configuration for the backend.

Every value can be overridden through the environment (app/api/.env).
"""

import os

from dotenv import load_dotenv


load_dotenv()


def _int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        return default


def _float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        return default


# ============================================================
# SERVICE
# ============================================================

PROJECT_NAME = "Drona HQ Sales Automation API"

VERSION = "2.0.0"

# Exact origins allowed by CORS. In production set FRONTEND_URL to the
# Vercel production domain, e.g. https://drona-hq.vercel.app
FRONTEND_URLS = [
    url.strip().rstrip("/")
    for url in os.getenv(
        "FRONTEND_URL",
        "http://localhost:3000,http://127.0.0.1:3000",
    ).split(",")
    if url.strip()
]

# Vercel gives every preview deployment its own generated hostname, so
# those cannot be listed one by one. Set FRONTEND_URL_REGEX to allow
# them, e.g. https://.*-my-team\.vercel\.app
#
# Credentials are allowed on these requests, so keep the pattern tight:
# never use a bare .* that would match any origin.
FRONTEND_URL_REGEX = os.getenv("FRONTEND_URL_REGEX", "").strip() or None


# ============================================================
# SUPABASE
# ============================================================

SUPABASE_URL = os.getenv("SUPABASE_URL")

SUPABASE_SERVICE_ROLE_KEY = os.getenv("SUPABASE_KEY")


# ============================================================
# GEMINI
# ============================================================

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")

DEFAULT_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash").strip()

# Used when the primary model stays saturated after every retry.
FALLBACK_MODEL = os.getenv(
    "GEMINI_FALLBACK_MODEL",
    "gemini-3.5-flash-lite",
).strip()

EMBEDDING_MODEL = os.getenv(
    "EMBEDDING_MODEL",
    "gemini-embedding-001",
).strip()

# knowledge_chunks.embedding is vector(768), so this must stay 768.
EMBEDDING_DIMENSIONS = 768


def model_for(agent_type: str) -> str:
    """Per-agent model override, e.g. RESEARCH_MODEL=gemini-3.6-flash."""

    return os.getenv(
        f"{agent_type.upper()}_MODEL",
        DEFAULT_MODEL,
    ).strip()


# ============================================================
# AGENT TYPES
# ============================================================

AGENT_TYPES = [
    "prospect_discovery",
    "icp_fitment",
    "research",
    "strategy",
    "personalization",
    "conversation",
    "followup",
]


# ============================================================
# RAG
# ============================================================

RAG_TOP_K = _int("RAG_TOP_K", 8)

RAG_MIN_SIMILARITY = _float("RAG_MIN_SIMILARITY", 0.35)

CHUNK_SIZE = _int("CHUNK_SIZE", 1200)

CHUNK_OVERLAP = _int("CHUNK_OVERLAP", 200)


# ============================================================
# ICP FITMENT
# ============================================================

ICP_FITMENT_CONCURRENCY = _int("ICP_FITMENT_CONCURRENCY", 10)

ICP_FITMENT_BATCH_SIZE = _int("ICP_FITMENT_BATCH_SIZE", 100)

ICP_FITMENT_MAX_RETRIES = _int("ICP_FITMENT_MAX_RETRIES", 3)

ICP_FITMENT_RETRY_DELAY = _float("ICP_FITMENT_RETRY_DELAY", 1.0)


# ============================================================
# STRATEGY
# ============================================================

DEFAULT_DAILY_TARGET = _int("DEFAULT_DAILY_TARGET", 20)

MAX_DAILY_TARGET = _int("MAX_DAILY_TARGET", 50)

STRATEGY_MIN_MATCH_SCORE = _int("STRATEGY_MIN_MATCH_SCORE", 70)

STRATEGY_MIN_CONFIDENCE = _int("STRATEGY_MIN_CONFIDENCE", 50)


# ============================================================
# DISCOVERY
# ============================================================

DISCOVERY_MAX_CANDIDATES = _int("DISCOVERY_MAX_CANDIDATES", 20)


# ============================================================
# PUBLIC URLS
# ============================================================

# The API's own public base URL, e.g. https://drona-api.up.railway.app
# Used to build unsubscribe links and to verify Twilio signatures.
PUBLIC_API_URL = os.getenv("PUBLIC_API_URL", "http://localhost:8000").strip().rstrip("/")

# Secret used to sign unsubscribe tokens. Falls back to the service key
# so links work out of the box, but set a dedicated value in production.
APP_SECRET = (
    os.getenv("APP_SECRET")
    or os.getenv("SUPABASE_KEY")
    or "dev-secret-change-me"
)


# ============================================================
# EMAIL - RESEND
# ============================================================

RESEND_API_KEY = os.getenv("RESEND_API_KEY", "").strip()

# Default sender; a campaign can override it in send_settings.
EMAIL_FROM = os.getenv("EMAIL_FROM", "").strip()          # "Asha <asha@mail.acme.com>"

# Domain configured for Resend inbound. Replies go to
# reply+<conversation_id>@<EMAIL_REPLY_DOMAIN> so they thread reliably.
EMAIL_REPLY_DOMAIN = os.getenv("EMAIL_REPLY_DOMAIN", "").strip()

RESEND_WEBHOOK_SECRET = os.getenv("RESEND_WEBHOOK_SECRET", "").strip()  # whsec_...

# Physical mailing address - required in commercial email (CAN-SPAM).
COMPANY_POSTAL_ADDRESS = os.getenv("COMPANY_POSTAL_ADDRESS", "").strip()


# ============================================================
# SMS + VOICE - TWILIO
# ============================================================

TWILIO_ACCOUNT_SID = os.getenv("TWILIO_ACCOUNT_SID", "").strip()
TWILIO_AUTH_TOKEN = os.getenv("TWILIO_AUTH_TOKEN", "").strip()
TWILIO_FROM_NUMBER = os.getenv("TWILIO_FROM_NUMBER", "").strip()          # +15551234567
TWILIO_MESSAGING_SERVICE_SID = os.getenv("TWILIO_MESSAGING_SERVICE_SID", "").strip()
TWILIO_VOICE_NAME = os.getenv("TWILIO_VOICE_NAME", "Polly.Joanna").strip()


# ============================================================
# LINKEDIN - UNIPILE
# ============================================================

UNIPILE_DSN = os.getenv("UNIPILE_DSN", "").strip().rstrip("/")           # https://api8.unipile.com:13851
UNIPILE_API_KEY = os.getenv("UNIPILE_API_KEY", "").strip()
UNIPILE_ACCOUNT_ID = os.getenv("UNIPILE_ACCOUNT_ID", "").strip()         # the connected LinkedIn account
UNIPILE_WEBHOOK_SECRET = os.getenv("UNIPILE_WEBHOOK_SECRET", "").strip()


# ============================================================
# ENRICHMENT - APOLLO
# ============================================================

APOLLO_API_KEY = os.getenv("APOLLO_API_KEY", "").strip()

# Ask Apollo for phone numbers too. Costs more credits and is delivered
# asynchronously by Apollo, so it is off by default.
APOLLO_REVEAL_PHONE = os.getenv("APOLLO_REVEAL_PHONE", "false").lower() == "true"

APOLLO_SEARCH_LIMIT = _int("APOLLO_SEARCH_LIMIT", 10)


# ============================================================
# SENDING DEFAULTS (a campaign's send_settings override these)
# ============================================================

DEFAULT_SEND_TIMEZONE = os.getenv("DEFAULT_SEND_TIMEZONE", "UTC").strip()
DEFAULT_WINDOW_START_HOUR = _int("DEFAULT_WINDOW_START_HOUR", 8)
DEFAULT_WINDOW_END_HOUR = _int("DEFAULT_WINDOW_END_HOUR", 18)
DEFAULT_SEND_DAYS = [
    int(day)
    for day in os.getenv("DEFAULT_SEND_DAYS", "1,2,3,4,5").split(",")
    if day.strip().isdigit()
]
DEFAULT_DAILY_CAPS = {
    "email": _int("DAILY_CAP_EMAIL", 50),
    "sms": _int("DAILY_CAP_SMS", 25),
    "linkedin": _int("DAILY_CAP_LINKEDIN", 20),
    "voice": _int("DAILY_CAP_VOICE", 10),
}

# Set false to let sends go out at any hour (e.g. while testing).
ENFORCE_SEND_WINDOW = os.getenv("ENFORCE_SEND_WINDOW", "true").lower() != "false"


# ============================================================
# BACKGROUND WORKER
# ============================================================

# Run the job worker and follow-up scheduler inside the API process.
# Set false on extra replicas if you run a dedicated worker.
WORKER_ENABLED = os.getenv("WORKER_ENABLED", "true").lower() != "false"
WORKER_POLL_SECONDS = _float("WORKER_POLL_SECONDS", 3.0)
WORKER_CONCURRENCY = _int("WORKER_CONCURRENCY", 2)
SCHEDULER_INTERVAL_SECONDS = _int("SCHEDULER_INTERVAL_SECONDS", 60)
