"""All settings in one place. Override any of them with environment variables or a .env file."""
import os

from dotenv import load_dotenv

load_dotenv()

# --- Keys ---
GROQ_API_KEY = os.getenv("GROQ_API_KEY", "")
GITHUB_TOKEN = os.getenv("GITHUB_TOKEN", "")           # read PRs (higher rate limit) and post reviews
WEBHOOK_SECRET = os.getenv("WEBHOOK_SECRET", "")       # GitHub webhook signature secret
API_KEY = os.getenv("API_KEY", "")                     # if set, POST /api/review requires it (X-API-Key header)

# --- Models: one provider, a model per agent role ---
LLM_PROVIDER = os.getenv("LLM_PROVIDER", "groq")       # groq | openai | anthropic | google
REVIEWER_MODEL = os.getenv("REVIEWER_MODEL", "openai/gpt-oss-120b")       # specialists + single agent
PLANNER_MODEL = os.getenv("PLANNER_MODEL", "openai/gpt-oss-120b")         # cheap triage is fine here
VERIFIER_MODEL = os.getenv("VERIFIER_MODEL", "openai/gpt-oss-120b")
FALLBACK_MODEL = os.getenv("FALLBACK_MODEL", "llama-3.3-70b-versatile")   # same provider; "" disables
TEMPERATURE = float(os.getenv("TEMPERATURE", "0.1"))

# --- Review mode ---
# multi  = planner + parallel specialists (+ verifier if VERIFY=true)
# single = one generalist agent per file (the v1 design), for comparison
REVIEW_MODE = os.getenv("REVIEW_MODE", "multi")
VERIFY = os.getenv("VERIFY", "true").lower() == "true"
SPECIALISTS = ("correctness", "security", "performance")
MAX_CONCURRENCY = int(os.getenv("MAX_CONCURRENCY", "3"))   # parallel LLM calls (free tiers rate-limit bursts)

# --- Noise control ---
MIN_SEVERITY = os.getenv("MIN_SEVERITY", "medium")           # low | medium | high | critical
MIN_CONFIDENCE = float(os.getenv("MIN_CONFIDENCE", "0.6"))
MAX_COMMENTS = int(os.getenv("MAX_COMMENTS", "15"))

# --- Size limits ---
MAX_FILES = int(os.getenv("MAX_FILES", "15"))
MAX_PATCH_CHARS = int(os.getenv("MAX_PATCH_CHARS", "12000"))
MAX_TOOL_ROUNDS = int(os.getenv("MAX_TOOL_ROUNDS", "3"))   # read_file look-ups per specialist
READ_FILE_MAX_LINES = 150

# --- Cost tracking (USD per 1M tokens): set to your provider's current prices ---
PRICE_INPUT_PER_M = float(os.getenv("PRICE_INPUT_PER_M", "0.15"))
PRICE_OUTPUT_PER_M = float(os.getenv("PRICE_OUTPUT_PER_M", "0.60"))

# --- Optional tracing ---
LANGFUSE_PUBLIC_KEY = os.getenv("LANGFUSE_PUBLIC_KEY", "")
LANGFUSE_SECRET_KEY = os.getenv("LANGFUSE_SECRET_KEY", "")

METRICS_DB = os.getenv("METRICS_DB", "metrics.db")

# Files never worth reviewing.
SKIP_SUFFIXES = (
    ".lock", "-lock.json", ".min.js", ".min.css", ".map", ".svg", ".png", ".jpg", ".jpeg",
    ".gif", ".ico", ".pdf", ".zip", ".woff", ".woff2", ".ttf", ".pyc", ".snap",
)
SKIP_NAMES = {"package-lock.json", "yarn.lock", "pnpm-lock.yaml", "poetry.lock",
              "Pipfile.lock", "go.sum", "Cargo.lock"}
SKIP_DIRS = ("node_modules/", "vendor/", "dist/", "build/", ".venv/", "__pycache__/", "migrations/")
