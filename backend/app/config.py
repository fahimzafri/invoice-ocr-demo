"""Runtime configuration, read from environment variables (and .env locally)."""

import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[2]
load_dotenv(ROOT / ".env")

OPENROUTER_API_KEY = os.getenv("OPENROUTER_API_KEY", "")
LLM_MODEL = os.getenv("LLM_MODEL", "google/gemini-3.8-flash")
OPENROUTER_URL = os.getenv("OPENROUTER_URL", "https://openrouter.ai/api/v1/chat/completions")
LLM_TIMEOUT_S = float(os.getenv("LLM_TIMEOUT_S", "120"))

ACCOUNTING_URL = os.getenv("ACCOUNTING_URL", "http://127.0.0.1:8080")
ACCOUNTING_API_KEY = os.getenv("ACCOUNTING_API_KEY", "demo-key-1234")

DATA_DIR = Path(os.getenv("DATA_DIR", ROOT / "data"))
INVOICES_DIR = Path(os.getenv("INVOICES_DIR", ROOT / "invoices"))
FRONTEND_DIST = Path(os.getenv("FRONTEND_DIST", ROOT / "frontend" / "dist"))

MAX_UPLOAD_MB = int(os.getenv("MAX_UPLOAD_MB", "10"))
# Max invoices extracted in parallel: protects OpenRouter rate limits and spend.
EXTRACTION_WORKERS = int(os.getenv("EXTRACTION_WORKERS", "4"))

# Our own company, as printed in the addressee block (御中).
OUR_COMPANY_KEYWORD = os.getenv("OUR_COMPANY_KEYWORD", "サンプル商事")

ALLOWED_SUFFIXES = {".pdf", ".jpg", ".jpeg", ".png"}
