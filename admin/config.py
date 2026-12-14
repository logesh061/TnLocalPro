"""Admin settings. It shares the website's customer database and private photo folder."""
import os
from dataclasses import dataclass, field
from pathlib import Path

from website import config as website


@dataclass(frozen=True)
class AdminSettings:
    secret_key: str = field(repr=False)
    port: int = 8781
    db_path: Path = website.PROJECT_ROOT / "data" / "enquiries.db"
    upload_dir: Path = website.PROJECT_ROOT / "data" / "enquiry_uploads"
    no_password: bool = False  # Only from the --no-password start option.


def load_settings() -> AdminSettings:
    website.load_dotenv(website.WEBSITE_ROOT / ".env")
    port = os.getenv("ADMIN_PORT", "8781")
    if not port.isdigit() or not 1024 <= int(port) <= 65535:
        raise website.ConfigError(f"ADMIN_PORT must be 1024-65535, got {port!r}")
    # A key of its own, so a website cookie can never be accepted here.
    return AdminSettings(website._dev_secret(website.PROJECT_ROOT / "data" / "admin_secret"), int(port))
