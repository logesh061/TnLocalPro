"""All website settings, including brand and contact details, live here."""
import os
import secrets
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

WEBSITE_ROOT = Path(__file__).resolve().parent
PROJECT_ROOT = WEBSITE_ROOT.parent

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
    db_path: Path = PROJECT_ROOT / "data" / "enquiries.db"
    upload_dir: Path = PROJECT_ROOT / "data" / "enquiry_uploads"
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
        secret = _dev_secret(PROJECT_ROOT / "data" / "website_secret")
    return Settings(
        env=env, port=int(raw_port), secret_key=secret,
        allowed_hosts=tuple(h.strip().lower() for h in
                            os.getenv("WEBSITE_ALLOWED_HOSTS", "").split(",") if h.strip()),
        sms_provider=os.getenv("WEBSITE_SMS_PROVIDER", "").strip().lower(),
        trusted_proxies=int(os.getenv("WEBSITE_TRUSTED_PROXIES", "0") or 0),
        brand_name=os.getenv("WEBSITE_BRAND_NAME") or BRAND_NAME,
        contact_phone=os.getenv("WEBSITE_CONTACT_PHONE") or CONTACT_PHONE,
        contact_email=os.getenv("WEBSITE_CONTACT_EMAIL") or CONTACT_EMAIL,
    )


def validate(settings: Settings) -> None:
    """Refuse unsafe combinations before the app starts."""
    if settings.db_path.name.lower() == "tnscrap.db":
        raise ConfigError("The website must never use the scraped-business database.")
    if len(settings.secret_key) < 32:
        raise ConfigError("WEBSITE_SECRET_KEY must be at least 32 characters. "
                          "For local development, set WEBSITE_ENV=development.")
    if settings.development:
        return
    if settings.sms_provider in ("development", "dev"):
        raise ConfigError("The development OTP adapter is not allowed in production.")
    if not settings.allowed_hosts:
        raise ConfigError("Set WEBSITE_ALLOWED_HOSTS for production.")
    if (settings.brand_name == BRAND_NAME or settings.contact_phone == CONTACT_PHONE
            or settings.contact_email == CONTACT_EMAIL):
        raise ConfigError("Replace the brand and contact placeholders before production.")
