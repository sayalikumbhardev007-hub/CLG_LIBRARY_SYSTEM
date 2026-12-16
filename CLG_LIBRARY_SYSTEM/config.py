"""Central configuration. Every value can be overridden with an environment
variable or a `.env` file (see `.env.example`)."""
import os
import secrets
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent

try:  # optional: load variables from .env if python-dotenv is installed
    from dotenv import load_dotenv
    load_dotenv(BASE_DIR / ".env")
except ImportError:  # pragma: no cover
    pass


def _bool(name, default=False):
    val = os.environ.get(name)
    if val is None:
        return default
    return val.strip().lower() in ("1", "true", "yes", "on")


def _int(name, default):
    try:
        return int(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


def _secret_key():
    """Use SECRET_KEY from the environment, otherwise create one once and keep
    it in instance/secret.key so logins survive a server restart."""
    env_key = os.environ.get("SECRET_KEY")
    if env_key:
        return env_key
    inst = BASE_DIR / "instance"
    inst.mkdir(exist_ok=True)
    key_file = inst / "secret.key"
    if key_file.exists():
        return key_file.read_text().strip()
    key = secrets.token_hex(32)
    key_file.write_text(key)
    return key


class Config:
    LIBRARY_NAME = os.environ.get("LIBRARY_NAME", "College Library")
    SECRET_KEY = _secret_key()
    DB_PATH = os.environ.get("DATABASE_PATH", str(BASE_DIR / "library.db"))
    SITE_URL = os.environ.get("SITE_URL", "http://127.0.0.1:5000").rstrip("/")

    # Session / cookie security
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    SESSION_COOKIE_SECURE = _bool("SESSION_COOKIE_SECURE", False)
    PERMANENT_SESSION_LIFETIME = 60 * 60 * 24 * 7  # 7 days ("remember me")
    MAX_CONTENT_LENGTH = 1024 * 1024
    SEND_FILE_MAX_AGE_DEFAULT = 60 * 60 * 24 * 365   # css/js/fonts are versioned with ?v=, so cache for a year
    COMPRESS_MIN_SIZE = 400
    COMPRESS_LEVEL = 6

    # Library rules.  The loan period and the renewal choices are FIXED on purpose
    # (not read from .env): every book is due exactly 7 days after it is issued, and a
    # student may extend it ONCE by 2 days or 1 week - never more than 7 extra days.
    LOAN_DAYS = 7
    RENEW_OPTIONS = (2, 7)                         # days a student can pick when renewing
    MAX_RENEWALS = 1                               # one renewal per loan
    MAX_LOANS = _int("MAX_LOANS", 3)               # books a student can hold
    FINE_PER_DAY = _int("FINE_PER_DAY", 2)         # rupees per overdue day
    HOLD_DAYS = _int("HOLD_DAYS", 2)               # days a reserved copy is held
    BLOCK_ON_FINES = _bool("BLOCK_ON_FINES", True)  # no new loans while fines/overdue
    PER_PAGE = _int("PER_PAGE", 12)

    # Email reminders
    REMINDER_DAYS_BEFORE = _int("REMINDER_DAYS_BEFORE", 2)
    OVERDUE_REMINDER_EVERY = _int("OVERDUE_REMINDER_EVERY", 3)
    # Secret for GET /cron/maintenance?key=...  (lets a free pinger such as cron-job.org
    # trigger the reminder job when the host puts the app to sleep). Empty = endpoint off.
    CRON_KEY = os.environ.get("CRON_KEY", "")
    ENABLE_SCHEDULER = _bool("ENABLE_SCHEDULER", True)
    SCHEDULER_INTERVAL_MIN = _int("SCHEDULER_INTERVAL_MIN", 60)

    # Flask-Mail (SMTP). Leave MAIL_USERNAME empty to run in simulation mode:
    # emails are written to the Email Log instead of being sent.
    MAIL_SERVER = os.environ.get("MAIL_SERVER", "smtp.gmail.com")
    MAIL_PORT = _int("MAIL_PORT", 587)
    MAIL_USE_TLS = _bool("MAIL_USE_TLS", True)
    MAIL_USE_SSL = _bool("MAIL_USE_SSL", False)
    MAIL_USERNAME = os.environ.get("MAIL_USERNAME", "")
    MAIL_PASSWORD = os.environ.get("MAIL_PASSWORD", "")
    MAIL_DEFAULT_SENDER = os.environ.get(
        "MAIL_DEFAULT_SENDER", os.environ.get("MAIL_USERNAME", "library@localhost"))
    MAIL_ENABLED = bool(os.environ.get("MAIL_USERNAME") and os.environ.get("MAIL_PASSWORD"))

    # Default admin (created on first run only). CHANGE THE PASSWORD after login.
    DEFAULT_ADMIN_NAME = os.environ.get("ADMIN_NAME", "Library Admin")
    DEFAULT_ADMIN_EMAIL = os.environ.get("ADMIN_EMAIL", "admin@library.com").lower()
    DEFAULT_ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "Admin@123")

    # Demo data (books, sample students, sample loans) on the very first run
    SEED_DEMO = _bool("SEED_DEMO", True)

    # Show the password-reset link on screen when email is not configured.
    # Only ever done for requests coming from localhost. Set to 0 in production.
    SHOW_RESET_LINK_ON_SCREEN = _bool("SHOW_RESET_LINK_ON_SCREEN", True)

    TESTING = False
