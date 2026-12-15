"""Admin settings. It shares the website's customer database and private photo folder."""
import os
from dataclasses import dataclass, field
from pathlib import Path

from backend.app import config as dashboard
from website import config as website


@dataclass(frozen=True)
class AdminSettings:
    secret_key: str = field(repr=False)
    port: int = 8781
    db_path: Path = website.DATA_DIR / "enquiries.db"
    upload_dir: Path = website.DATA_DIR / "enquiry_uploads"
    no_password: bool = False  # Only from the --no-password start option.
    messenger: bool = False  # Whether WEBSITE_MESSAGING_PROVIDER is set (only to tell the admin).
    scraper_db_path: Path | None = None  # The dashboard's database, only for backup and restore.
    env: str = "production"  # ADMIN_ENV. --no-password is refused unless this is "development".
    @property
    def scraper_db(self) -> Path:
        return self.scraper_db_path or self.db_path.parent / "tnscrap.db"

    @property
    def development(self) -> bool:
        return self.env == "development"


def load_settings() -> AdminSettings:
    website.load_dotenv(website.WEBSITE_ROOT / ".env")
    port = os.getenv("ADMIN_PORT", "8781")
    if not port.isdigit() or not 1024 <= int(port) <= 65535:
        raise website.ConfigError(f"ADMIN_PORT must be 1024-65535, got {port!r}")
    env = os.getenv("ADMIN_ENV", "production").strip().lower()
    if env not in ("development", "production"):
        raise website.ConfigError(f"ADMIN_ENV must be development or production, got {env!r}")
    # A key of its own, so a website cookie can never be accepted here.
    return AdminSettings(website._dev_secret(website.DATA_DIR / "admin_secret"),
                         int(port), env=env, messenger=bool(os.getenv("WEBSITE_MESSAGING_PROVIDER", "").strip()), scraper_db_path=dashboard.load_settings().db_path)
