"""
Centralized configuration for the Tender Intelligence Agent.
All constants, env vars, and validation in one place.
"""

import os
import logging
from pathlib import Path
from dotenv import load_dotenv

load_dotenv()

# --- Project Root ---
PROJECT_ROOT: Path = Path(__file__).parent
DATA_DIR: Path = PROJECT_ROOT / "data"
BIDS_DIR: Path = DATA_DIR / "bids"

# --- Telegram ---
TELEGRAM_BOT_TOKEN: str = os.environ.get("TELEGRAM_BOT_TOKEN", "")
ADMIN_CHAT_ID: str = os.environ.get("ADMIN_CHAT_ID", "")

# --- Google AI ---
GOOGLE_API_KEY: str = os.environ.get("GOOGLE_API_KEY", "")
GEMINI_MODEL: str = "gemini-2.5-flash"

# --- Database ---
DB_NAME: str = "tenders.db"

# SQL injection prevention
VALID_USER_FIELDS: set[str] = {
    "name", "gstn", "business_type", "sector", "keywords", "last_notified"
}

# --- GeM BidPlus Portal ---
GEM_BASE_URL: str = "https://bidplus.gem.gov.in"
GEM_ALL_BIDS_URL: str = f"{GEM_BASE_URL}/all-bids"
GEM_BID_DOCUMENT_URL: str = f"{GEM_BASE_URL}/showbidDocument"
GEM_ADVANCE_SEARCH_URL: str = f"{GEM_BASE_URL}/advance-search"

# --- Scraper Settings ---
SCRAPER_HEADLESS: bool = True
SCRAPER_PAGE_LOAD_TIMEOUT: int = 60000  # ms
SCRAPER_NAV_TIMEOUT: int = 30000        # ms
SCRAPER_DEFAULT_PAGES: int = 5          # pages to scrape per run
SCRAPER_INTER_PAGE_DELAY: float = 2.0   # seconds between pages
SCRAPER_DOWNLOAD_TIMEOUT: int = 30      # seconds for PDF download
SCRAPER_MAX_RETRIES: int = 3

# --- PDF Processing ---
PDF_MIN_TEXT_LENGTH: int = 100  # below this, consider OCR

# --- Bot Job Intervals ---
PIPELINE_INTERVAL: int = 7200       # 2 hours in seconds
DAILY_SYNC_HOUR: int = 1
DAILY_SYNC_MINUTE: int = 0

# --- AI Engine / Rate Limiter ---
GEMINI_RPM: int = 14                   # requests per minute (free tier = 15)
GEMINI_BACKOFF_SECONDS: float = 60.0   # global pause on 429

# --- Logging ---
LOG_FILE: str = "bot.log"
LOG_FORMAT: str = "%(asctime)s - %(name)s - %(levelname)s - %(message)s"
LOG_LEVEL: int = logging.INFO
LOG_MAX_BYTES: int = 10 * 1024 * 1024  # 10 MB
LOG_BACKUP_COUNT: int = 5

# --- User Agent (for httpx downloads) ---
USER_AGENT: str = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/120.0.0.0 Safari/537.36"
)


def validate_config() -> list[str]:
    """Validate critical configuration. Returns list of errors."""
    errors: list[str] = []
    if not TELEGRAM_BOT_TOKEN:
        errors.append("TELEGRAM_BOT_TOKEN is not set")
    if not GOOGLE_API_KEY:
        errors.append("GOOGLE_API_KEY is not set (AI will use keyword fallback)")
    return errors


def ensure_dirs() -> None:
    """Create required data directories."""
    BIDS_DIR.mkdir(parents=True, exist_ok=True)
