"""All website settings, including brand and contact details, live here."""
import os
import secrets
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

WEBSITE_ROOT = Path(__file__).resolve().parent
PROJECT_ROOT = WEBSITE_ROOT.parent


def _data_dir() -> Path:
    """Where the customer database and photos live: `data/` beside the code, or the folder named
    by TNLOCALPRO_DATA_DIR (relative to the project folder). Never a machine-specific path."""
    raw = os.getenv("TNLOCALPRO_DATA_DIR", "").strip()
    return PROJECT_ROOT / raw if raw else PROJECT_ROOT / "data"


DATA_DIR = _data_dir()

# Placeholders on purpose. Set the real values with the WEBSITE_* variables.
BRAND_NAME = "YOUR BRAND NAME"
CONTACT_PHONE = "PHONE NUMBER TO BE CONFIGURED"
CONTACT_EMAIL = "EMAIL TO BE CONFIGURED"


class ConfigError(RuntimeError):
    pass


@dataclass(frozen=True)
class Settings:
    env: str = "production"
    port: int = 8780
    db_path: Path = DATA_DIR / "enquiries.db"
    upload_dir: Path = DATA_DIR / "enquiry_uploads"
    secret_key: str = field(default="", repr=False)
    allowed_hosts: tuple = ()
    sms_provider: str = ""
    trusted_proxies: int = 0
    brand_name: str = BRAND_NAME
    contact_phone: str = CONTACT_PHONE
    contact_email: str = CONTACT_EMAIL
    # Upload safety limits.
    max_storage_bytes: int = 500 * 1024 * 1024
    min_free_bytes: int = 500 * 1024 * 1024
    otp_daily_limit: int = 200
    # Lead distribution (Phase 4). After a provider claims a lead the customer has this long to
    # answer: one reminder after `lead_reminder_minutes`, then the reservation expires.
    lead_reminder_minutes: int = 30
    lead_expiry_minutes: int = 120
    lead_tick_seconds: int = 60  # How often the background worker looks for due reminders/expiries.
    messaging_provider: str = ""  # WEBSITE_MESSAGING_PROVIDER: how provider and customer messages are sent.
    lead_worker: bool = False  # Start the background worker (set by load_settings; tests leave it off).
    public_url: str = ""  # WEBSITE_PUBLIC_URL: the address customers open, used in message links.

    @property
    def development(self) -> bool:
        return self.env == "development"


def _dev_secret(path: Path) -> str:
    """A random key kept beside the database so restarts keep sessions."""
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as handle:
            handle.write(secrets.token_hex(32))
    except FileExistsError:
        pass
    return path.read_text().strip()


MAX_PROXIES = 3


def _proxy_count(raw: str) -> int:
    """How many reverse proxies sit in front of the app (0 = none, clients connect directly).
    Too low and every visitor shares the proxy's address; too high and a visitor can forge
    X-Forwarded-For to dodge the per-address rate limits. So it must be exact."""
    raw = (raw or "0").strip()
    if not raw.isascii() or not raw.isdigit() or int(raw) > MAX_PROXIES:
        raise ConfigError(f"WEBSITE_TRUSTED_PROXIES must be a whole number 0-{MAX_PROXIES}, "
                          f"got {raw!r}")
    return int(raw)


def _minutes(name: str, default: int, low: int, high: int) -> int:
    raw = os.getenv(name, "").strip() or str(default)
    if not raw.isascii() or not raw.isdigit() or not low <= int(raw) <= high:
        raise ConfigError(f"{name} must be a whole number {low}-{high}, got {raw!r}")
    return int(raw)


def load_settings() -> Settings:
    load_dotenv(WEBSITE_ROOT / ".env")
    env = os.getenv("WEBSITE_ENV", "production").strip().lower()
    if env not in ("development", "production"):
        raise ConfigError(f"WEBSITE_ENV must be development or production, got {env!r}")
    raw_port = os.getenv("WEBSITE_PORT", "8780")
    if not raw_port.isdigit() or not 1024 <= int(raw_port) <= 65535:
        raise ConfigError(f"WEBSITE_PORT must be 1024-65535, got {raw_port!r}")
    secret = os.getenv("WEBSITE_SECRET_KEY", "")
    if not secret and env == "development":
        secret = _dev_secret(DATA_DIR / "website_secret")
    return Settings(
        env=env, port=int(raw_port), secret_key=secret,
        allowed_hosts=tuple(h.strip().lower() for h in
                            os.getenv("WEBSITE_ALLOWED_HOSTS", "").split(",") if h.strip()),
        sms_provider=os.getenv("WEBSITE_SMS_PROVIDER", "").strip().lower(),
        trusted_proxies=_proxy_count(os.getenv("WEBSITE_TRUSTED_PROXIES", "0")),
        brand_name=os.getenv("WEBSITE_BRAND_NAME") or BRAND_NAME,
        contact_phone=os.getenv("WEBSITE_CONTACT_PHONE") or CONTACT_PHONE,
        contact_email=os.getenv("WEBSITE_CONTACT_EMAIL") or CONTACT_EMAIL,
        lead_reminder_minutes=_minutes("WEBSITE_LEAD_REMINDER_MINUTES", 30, 1, 2880),
        lead_expiry_minutes=_minutes("WEBSITE_LEAD_EXPIRY_MINUTES", 120, 2, 10080),
        lead_tick_seconds=_minutes("WEBSITE_LEAD_TICK_SECONDS", 60, 5, 3600),
        messaging_provider=os.getenv("WEBSITE_MESSAGING_PROVIDER", "").strip().lower(),
        public_url=os.getenv("WEBSITE_PUBLIC_URL", "").strip().rstrip("/"),
        lead_worker=os.getenv("WEBSITE_LEAD_WORKER", "on").strip().lower() != "off",
    )


def validate(settings: Settings) -> None:
    """Refuse unsafe combinations before the app starts."""
    if settings.db_path.name.lower() == "tnscrap.db":
        raise ConfigError("The website must never use the scraped-business database.")
    if len(settings.secret_key) < 32:
        raise ConfigError("WEBSITE_SECRET_KEY must be at least 32 characters. "
                          "For local development, set WEBSITE_ENV=development.")
    if not 1 <= settings.lead_reminder_minutes < settings.lead_expiry_minutes:
        raise ConfigError("The customer reminder must come before the reservation expires: "
                          "WEBSITE_LEAD_REMINDER_MINUTES < WEBSITE_LEAD_EXPIRY_MINUTES.")
    if settings.public_url and not settings.public_url.startswith(
            ("https://",) if not settings.development else ("http://", "https://")):
        raise ConfigError("WEBSITE_PUBLIC_URL must start with https:// (http:// only in development).")
    if settings.development:
        return
    if settings.sms_provider in ("development", "dev"):
        raise ConfigError("The development OTP adapter is not allowed in production.")
    if not settings.allowed_hosts:
        raise ConfigError("Set WEBSITE_ALLOWED_HOSTS for production.")
    if (settings.brand_name == BRAND_NAME or settings.contact_phone == CONTACT_PHONE
            or settings.contact_email == CONTACT_EMAIL):
        raise ConfigError("Replace the brand and contact placeholders before production.")
