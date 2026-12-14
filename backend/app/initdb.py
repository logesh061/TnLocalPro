"""Create or upgrade the database: python3 -m backend.app.initdb"""
from backend.app.config import load_settings
from backend.services.db import migrate

settings = load_settings()
print(f"{settings.db_path}: schema version {migrate(settings.db_path)}")
