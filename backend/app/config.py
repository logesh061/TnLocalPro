"""Environment-driven settings."""
import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

from website.config import DATA_DIR

PROJECT_ROOT = Path(__file__).resolve().parents[2]
HOST = "127.0.0.1"  # Deliberately not configurable: the app is local only.


@dataclass(frozen=True)
class Settings:
    port: int
    db_path: Path
    log_level: str


def load_settings() -> Settings:
    load_dotenv(PROJECT_ROOT / ".env")
    raw_port = os.getenv("TNSCRAP_PORT", "8765")
    if not raw_port.isdigit() or not 1024 <= int(raw_port) <= 65535:
        raise ValueError(f"TNSCRAP_PORT must be 1024-65535, got {raw_port!r}")
    db_path = Path(os.getenv("TNSCRAP_DB_PATH") or DATA_DIR / "tnscrap.db")
    if not db_path.is_absolute():
        db_path = PROJECT_ROOT / db_path
    log_level = os.getenv("TNSCRAP_LOG_LEVEL", "INFO").upper()
    if log_level not in {"DEBUG", "INFO", "WARNING", "ERROR"}:
        raise ValueError(f"Unknown TNSCRAP_LOG_LEVEL {log_level!r}")
    return Settings(int(raw_port), db_path, log_level)
