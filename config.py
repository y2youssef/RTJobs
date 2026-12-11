"""
config.py
Single source of truth. All paths and credentials imported from here.
"""

import math
import os

from dotenv import load_dotenv

load_dotenv()

# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------
LINKEDIN_PROFILE_DIR = os.path.abspath(
    os.environ.get("LINKEDIN_PROFILE_DIR", "./chromeprofile")
)
DATA_DIR = os.environ.get("DATA_DIR", ".")
MARKUP_DIR = os.environ.get("MARKUP_DIR", os.path.join(DATA_DIR, "markup"))

DB_PATH = os.path.join(DATA_DIR, "rtjobs.db")
# How long a write waits for another process's write lock before failing
# (sqlite3 busy timeout). It was 30 s until 2026-12-06: on the PC's busy hard
# disk the cycle's startup step held the lock 30-60 s, and the workers crashed
# on "database is locked" (20 restarts in 9 hours). Waiting is always better
# than crashing; holds are short since then (core/db.init_db).
DB_BUSY_TIMEOUT_SECONDS = float(os.environ.get("DB_BUSY_TIMEOUT_SECONDS", "300"))

# ---------------------------------------------------------------------------
# Browser
# ---------------------------------------------------------------------------
HEADLESS = os.environ.get("HEADLESS", "false").lower() == "true"

# Remote debugging port so you can attach to the live headful browser
# (chrome://inspect or any CDP client). Docker maps it to localhost
# via host networking (see docker-compose.yaml).
CHROME_DEBUG_PORT = int(os.environ.get("CHROME_DEBUG_PORT", "9222"))

# Scrape cadence. Compose feeds the same value to ofelia's "*/N" cron, and
# main.py uses it to start the next cycle at once after an overrun. Must
# divide 60 so ticks are evenly spaced on the clock.
SCRAPE_INTERVAL_MINUTES = int(os.environ.get("SCRAPE_INTERVAL_MINUTES", "3"))
if SCRAPE_INTERVAL_MINUTES < 1 or 60 % SCRAPE_INTERVAL_MINUTES:
    raise ValueError("SCRAPE_INTERVAL_MINUTES must divide 60 (1, 2, 3, 4, 5, 6, 10, 12, 15, 20, 30, 60)")

# Chrome's sandbox cannot start in the container (no user namespaces for the
# unprivileged user: "Failed to move to new namespace"), so --no-sandbox is
# applied there only. "auto" = detect Docker; set true/false to override.
_no_sandbox = os.environ.get("CHROME_NO_SANDBOX", "auto").lower()
CHROME_NO_SANDBOX = os.path.exists("/.dockerenv") if _no_sandbox == "auto" else _no_sandbox == "true"
del _no_sandbox

# Boards run as parallel child processes (own Chrome + CDP port each:
# CHROME_DEBUG_PORT + 0/1/2/3 for LinkedIn/Wuzzuf/Indeed/NaukriGulf) inside ONE cycle, so a
# cycle lasts as long as its slowest board. false = one after another.
BOARDS_PARALLEL = os.environ.get("BOARDS_PARALLEL", "true").lower() == "true"
# Wall-clock cap per board run, excluding waits for a person (checkpoint /
# emailed code). Normal runs take 5-30s, Cloudflare solves ~135s.
BOARD_TIME_BUDGET_SECONDS = int(os.environ.get("BOARD_TIME_BUDGET_SECONDS", "300"))
if BOARD_TIME_BUDGET_SECONDS < 60:
    raise ValueError("BOARD_TIME_BUDGET_SECONDS must be at least 60")
# How long Chrome may take to open its DevTools endpoint before the run fails
# ("Chrome CDP endpoint never came up"); counted BEFORE the board's time budget.
# On the PC's shared HDD about a third of cycles start Chrome slowly (Dec 5-11:
# average ~6.5 s, many 20-30 s, all four boards at once). With 30 s, 1-6 runs a
# day failed, 22 on 2026-12-11 (10 of them in one hour), each a lost run + alert.
CHROME_START_TIMEOUT_SECONDS = float(os.environ.get("CHROME_START_TIMEOUT_SECONDS", "60"))
if CHROME_START_TIMEOUT_SECONDS <= 0:
    raise ValueError("CHROME_START_TIMEOUT_SECONDS must be positive")

# Kill stray chrome processes before starting (container-only safety net)
KILL_CHROME_ON_START = os.environ.get("KILL_CHROME_ON_START", "false").lower() == "true"

# ---------------------------------------------------------------------------
# LinkedIn
# ---------------------------------------------------------------------------
LINKEDIN_ENABLED = os.environ.get("LINKEDIN_ENABLED", "true").lower() == "true"
LINKEDIN_SEARCH_URL = (
    "https://www.linkedin.com/jobs/search/"
    "?distance=25&geoId=106155005&keywords=&origin=JOB_SEARCH_PAGE_JOB_FILTER"
    "&refresh=true&sortBy=DD"
)
# Landing page for login: already-logged-in sessions get redirected to the
# feed; logged-out ones get the credential form directly.
LINKEDIN_LOGIN_URL = "https://www.linkedin.com/login"
LINKEDIN_EMAIL = os.environ.get("LINKEDIN_EMAIL", "")
LINKEDIN_PASSWORD = os.environ.get("LINKEDIN_PASSWORD", "")
LINKEDIN_NAVIGATION_TIMEOUT_SECONDS = int(os.environ.get("LINKEDIN_NAVIGATION_TIMEOUT_SECONDS", "20"))
if not 1 <= LINKEDIN_NAVIGATION_TIMEOUT_SECONDS <= 60:
    raise ValueError("LINKEDIN_NAVIGATION_TIMEOUT_SECONDS must be between 1 and 60")
LINKEDIN_NAVIGATION_RETRY_DELAY_SECONDS = int(os.environ.get("LINKEDIN_NAVIGATION_RETRY_DELAY_SECONDS", "3"))
if not 1 <= LINKEDIN_NAVIGATION_RETRY_DELAY_SECONDS <= 30:
    raise ValueError("LINKEDIN_NAVIGATION_RETRY_DELAY_SECONDS must be between 1 and 30")

# The recent window (boards/linkedin/scraper.py) is read in pages of 25; 16
# pages cover 400 jobs, about 3x a weekday's busiest two hours. A larger
# window alerts (window_complete) and its remainder is read on later runs.
LINKEDIN_MAX_WINDOW_PAGES = int(os.environ.get("LINKEDIN_MAX_WINDOW_PAGES", "16"))
# Posting records fetched per run (oldest listing first). Steady state is 1-5
# per run; after an outage the window's backlog is read over a few runs
# instead of one burst (the old page flow opened at most 25 per run).
LINKEDIN_MAX_DETAILS_PER_RUN = int(os.environ.get("LINKEDIN_MAX_DETAILS_PER_RUN", "40"))
if not 1 <= LINKEDIN_MAX_WINDOW_PAGES <= 40:
    raise ValueError("LINKEDIN_MAX_WINDOW_PAGES must be between 1 and 40")
if not 1 <= LINKEDIN_MAX_DETAILS_PER_RUN <= 200:
    raise ValueError("LINKEDIN_MAX_DETAILS_PER_RUN must be between 1 and 200")

# How long (seconds) to keep the browser open waiting for a manual
# checkpoint/2FA solve via CDP before aborting the run.
CHECKPOINT_WAIT_SECONDS = int(os.environ.get("CHECKPOINT_WAIT_SECONDS", "600"))

# ---------------------------------------------------------------------------
# Wuzzuf
# ---------------------------------------------------------------------------
WUZZUF_ENABLED = os.environ.get("WUZZUF_ENABLED", "true").lower() == "true"
WUZZUF_SEARCH_URL = os.environ.get("WUZZUF_SEARCH_URL", "https://wuzzuf.net/search/jobs?q=&start=0")
WUZZUF_PROFILE_DIR = os.path.abspath(
    os.environ.get("WUZZUF_PROFILE_DIR", "./wuzzufprofile")
)

# ---------------------------------------------------------------------------
# Indeed
# ---------------------------------------------------------------------------
# Disabled by default until the board is verified live (see INDEED.md).
INDEED_ENABLED = os.environ.get("INDEED_ENABLED", "false").lower() == "true"
INDEED_SEARCH_URL = os.environ.get(
    "INDEED_SEARCH_URL",
    "https://eg.indeed.com/jobs?q=&l=%D9%85%D8%B5%D8%B1&radius=100&sort=date",
)
# Login-gated since ~Oct 2026: anonymous sessions 403-redirect to
# /account/login?branding=login-required&from=bot-detection-anonymous.
# Flow is email -> Continue -> "Sign in with a code instead" (code emailed,
# user DMs it back to the bot — see boards/indeed/login.py). One-time per
# session: cookies persist in the profile volume like LinkedIn.
INDEED_LOGIN_URL = "https://eg.indeed.com/account/login?branding=login-required"
INDEED_EMAIL = os.environ.get("INDEED_EMAIL", "")
# How long (seconds) a run holds the browser open waiting for the user to
# DM the emailed code to the bot before giving up (next tick retries).
INDEED_CODE_WAIT_SECONDS = int(os.environ.get("INDEED_CODE_WAIT_SECONDS", "600"))
# Automatic sign-in code (INDEED.md "Automatic sign-in code"): an Apps Script web
# app inside the mailbox that receives Indeed's codes (scripts/indeed_code_relay/)
# returns the newest genuine code. Both private (.env only); empty = Telegram only.
INDEED_CODE_RELAY_URL = os.environ.get("INDEED_CODE_RELAY_URL", "").strip()
INDEED_CODE_RELAY_SECRET = os.environ.get("INDEED_CODE_RELAY_SECRET", "").strip()
# How long a run waits for the code email through the relay before it falls
# back to asking on Telegram.
INDEED_CODE_RELAY_WAIT_SECONDS = int(os.environ.get("INDEED_CODE_RELAY_WAIT_SECONDS", "120"))
INDEED_PROFILE_DIR = os.path.abspath(
    os.environ.get("INDEED_PROFILE_DIR", "./indeedprofile")
)

# ---------------------------------------------------------------------------
# NaukriGulf
# ---------------------------------------------------------------------------
# Public (no login), Akamai Bot Manager, client-rendered: jobs come from the
# search API response the page receives (see NAUKRIGULF.md). Disabled by
# default until verified live.
NAUKRIGULF_ENABLED = os.environ.get("NAUKRIGULF_ENABLED", "false").lower() == "true"
NAUKRIGULF_SEARCH_URL = os.environ.get(
    "NAUKRIGULF_SEARCH_URL", "https://www.naukrigulf.com/jobs-in-egypt?freshness=1&xz=1_3_5")
NAUKRIGULF_PROFILE_DIR = os.path.abspath(
    os.environ.get("NAUKRIGULF_PROFILE_DIR", "./naukrigulfprofile")
)

# ---------------------------------------------------------------------------
# Telegram
# ---------------------------------------------------------------------------
TELEGRAM_TOKEN = os.environ.get("TELEGRAM_TOKEN", "")
TELEGRAM_API_BASE_URL = os.environ.get("TELEGRAM_API_BASE_URL", "https://api.telegram.org").rstrip("/")
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "")
TELEGRAM_FAILURE_CHAT_ID = os.environ.get(
    "TELEGRAM_FAILURE_CHAT_ID", os.environ.get("TELEGRAM_TEST_ID", "")
)

# Validate required env vars at import time with a friendly error (instead
# of a bare KeyError). Collect all missing keys before raising.
_missing = [k for k, v in {
    "TELEGRAM_TOKEN": TELEGRAM_TOKEN,
    "TELEGRAM_CHAT_ID": TELEGRAM_CHAT_ID,
}.items() if not v]
# Failure channel is optional, but warn if neither is set (alerts silently dropped).
if _missing:
    raise RuntimeError(
        f"Missing required env vars: {', '.join(_missing)}. "
        "Set them in .env (see README §1)."
    )
del _missing

# Optional dead-man healthcheck (see B4 / README).
HEALTHCHECK_URL = os.environ.get("HEALTHCHECK_URL", "").strip()

# ---------------------------------------------------------------------------
# Login retries / cooldown
# ---------------------------------------------------------------------------
MAX_LOGIN_RETRIES = int(os.environ.get("MAX_LOGIN_RETRIES", "3"))
# Cooldown after the 1st, 2nd, 3rd+ consecutive failure.
LOGIN_COOLDOWN_SECONDS = [5 * 60, 15 * 60, 30 * 60]

# ---------------------------------------------------------------------------
# Markup snapshots
# ---------------------------------------------------------------------------
MAX_SNAPSHOTS_PER_KIND = int(os.environ.get("MAX_SNAPSHOTS_PER_KIND", "20"))

# ---------------------------------------------------------------------------
# Reposts: an employer refreshing an old listing keeps its job ID, so dedupe
# hides it. A known job whose board listing time is REPOST_MIN_GAP_HOURS newer
# than what we stored is a repost; it is re-sent (tagged) only when our last
# delivery is older than REPOST_REDELIVER_AFTER_DAYS. Every repost is recorded.
# ---------------------------------------------------------------------------
REPOST_MIN_GAP_HOURS = int(os.environ.get("REPOST_MIN_GAP_HOURS", "24"))
REPOST_REDELIVER_AFTER_DAYS = int(os.environ.get("REPOST_REDELIVER_AFTER_DAYS", "7"))
if REPOST_MIN_GAP_HOURS < 1 or REPOST_REDELIVER_AFTER_DAYS < 0:
    raise ValueError("REPOST_MIN_GAP_HOURS must be >= 1 and REPOST_REDELIVER_AFTER_DAYS >= 0")

# Enrichment is staged separately from scraping. Enable after reviewing a
# dry run; the existing single-channel delivery remains the default.
ENRICHMENT_ENABLED = os.environ.get("ENRICHMENT_ENABLED", "false").lower() == "true"
CLASSIFIED_DELIVERY_ENABLED = os.environ.get("CLASSIFIED_DELIVERY_ENABLED", "false").lower() == "true"
# A semantic schema marker prevents historical industry results being delivered
# by the new family router. Content-cache keys also include prompt/schema hashes.
ENRICHMENT_SCHEMA_VERSION = "job_family_v2"
OPENROUTER_API_KEY = os.environ.get("OPENROUTER_API_KEY") or os.environ.get("OPENROUTER_API", "")
OPENROUTER_BASE_URL = os.environ.get("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1").rstrip("/")
CLASSIFIER_MODEL = os.environ.get("CLASSIFIER_MODEL", "openai/gpt-6-luna")
CLASSIFIER_TIMEOUT_SECONDS = int(os.environ.get("CLASSIFIER_TIMEOUT_SECONDS", "300"))
CLASSIFIER_MAX_OUTPUT_TOKENS = int(os.environ.get("CLASSIFIER_MAX_OUTPUT_TOKENS", "2200"))
CLASSIFIER_MAX_INPUT_CHARS = int(os.environ.get("CLASSIFIER_MAX_INPUT_CHARS", "0"))
CLASSIFIER_DAILY_BUDGET_USD = float(os.environ.get("CLASSIFIER_DAILY_BUDGET_USD", "1"))
CLASSIFIER_MAX_ATTEMPTS = int(os.environ.get("CLASSIFIER_MAX_ATTEMPTS", "3"))
# MAX_ATTEMPTS remains a compatibility alias for the alert threshold, never a
# terminal retry limit. Infrastructure failures stay pending indefinitely.
CLASSIFIER_ALERT_AFTER_FAILURES = int(os.environ.get("CLASSIFIER_ALERT_AFTER_FAILURES", str(CLASSIFIER_MAX_ATTEMPTS)))
CLASSIFIER_RETRY_MAX_SECONDS = int(os.environ.get("CLASSIFIER_RETRY_MAX_SECONDS", "3600"))
CLASSIFIER_VALIDATION_RETRY_MAX_SECONDS = int(os.environ.get("CLASSIFIER_VALIDATION_RETRY_MAX_SECONDS", "120"))
# Recovery/retry intervals: committed work wakes workers immediately.
ENRICHMENT_POLL_SECONDS = int(os.environ.get("ENRICHMENT_POLL_SECONDS", "30"))
NOTIFY_BATCH_SIZE = int(os.environ.get("NOTIFY_BATCH_SIZE", "50"))
NOTIFY_PER_CHANNEL_LIMIT = int(os.environ.get("NOTIFY_PER_CHANNEL_LIMIT", "20"))
TELEGRAM_CHANNELS_JSON = os.environ.get("TELEGRAM_CHANNELS_JSON", "").strip()
DELIVERY_POLL_SECONDS = int(os.environ.get("DELIVERY_POLL_SECONDS", "2"))
PIPELINE_MONITOR_INTERVAL_SECONDS = int(os.environ.get("PIPELINE_MONITOR_INTERVAL_SECONDS", "60"))
PIPELINE_QUEUE_STALE_SECONDS = int(os.environ.get("PIPELINE_QUEUE_STALE_SECONDS", "900"))
PIPELINE_WORKER_STALE_SECONDS = int(os.environ.get("PIPELINE_WORKER_STALE_SECONDS", "900"))
PIPELINE_SCRAPER_STALE_SECONDS = int(os.environ.get("PIPELINE_SCRAPER_STALE_SECONDS", "1800"))
PIPELINE_DELIVERY_ALERT_ATTEMPTS = int(os.environ.get("PIPELINE_DELIVERY_ALERT_ATTEMPTS", "3"))
PIPELINE_ALERT_RETRY_SECONDS = int(os.environ.get("PIPELINE_ALERT_RETRY_SECONDS", "300"))
PIPELINE_STARTUP_GRACE_SECONDS = int(os.environ.get("PIPELINE_STARTUP_GRACE_SECONDS", "180"))
# A failure that lasts is alerted again every N seconds ("still failing"; 0 =
# once per episode). Oct 21-23: LinkedIn was down 2.5 days after ONE alert.
PIPELINE_ALERT_REMIND_SECONDS = int(os.environ.get("PIPELINE_ALERT_REMIND_SECONDS", "10800"))
if PIPELINE_ALERT_REMIND_SECONDS < 0:
    raise ValueError("PIPELINE_ALERT_REMIND_SECONDS must be nonnegative")
# A board whose runs complete ok but save no new job for this many hours is
# alerted (board_quiet_<board>): the search may return nothing new after a
# filter/location/API change. LinkedIn's longest normal gap Sep 25-Oct 20 was
# 3.2 h; the other boards have natural gaps of 7-20 h, so only LinkedIn.
BOARD_QUIET_ALERT_HOURS = {"linkedin": float(os.environ.get("LINKEDIN_QUIET_ALERT_HOURS", "6"))}

# Reject invalid bounds before a worker can issue paid requests or busy-loop.
for _name in ("CLASSIFIER_TIMEOUT_SECONDS", "CLASSIFIER_MAX_OUTPUT_TOKENS",
              "CLASSIFIER_MAX_ATTEMPTS",
              "ENRICHMENT_POLL_SECONDS",
              "NOTIFY_BATCH_SIZE", "NOTIFY_PER_CHANNEL_LIMIT"):
    if globals()[_name] <= 0:
        raise ValueError(f"{_name} must be positive")
for _name in ("CLASSIFIER_ALERT_AFTER_FAILURES", "CLASSIFIER_RETRY_MAX_SECONDS", "CLASSIFIER_VALIDATION_RETRY_MAX_SECONDS",
              "DELIVERY_POLL_SECONDS", "PIPELINE_MONITOR_INTERVAL_SECONDS",
              "PIPELINE_QUEUE_STALE_SECONDS", "PIPELINE_WORKER_STALE_SECONDS",
              "PIPELINE_SCRAPER_STALE_SECONDS", "PIPELINE_DELIVERY_ALERT_ATTEMPTS",
              "PIPELINE_ALERT_RETRY_SECONDS", "PIPELINE_STARTUP_GRACE_SECONDS"):
    if globals()[_name] <= 0:
        raise ValueError(f"{_name} must be positive")
if not math.isfinite(CLASSIFIER_DAILY_BUDGET_USD) or CLASSIFIER_DAILY_BUDGET_USD < 0:
    raise ValueError("CLASSIFIER_DAILY_BUDGET_USD must be finite and nonnegative")
if CLASSIFIER_MAX_INPUT_CHARS < 0:
    raise ValueError("CLASSIFIER_MAX_INPUT_CHARS must be nonnegative (0 preserves full input)")
del _name
