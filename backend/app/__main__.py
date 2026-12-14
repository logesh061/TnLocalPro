"""Run with: python3 -m backend.app"""
from backend.app.config import HOST, load_settings
from backend.app.factory import create_app

settings = load_settings()
create_app(settings).run(host=HOST, port=settings.port, debug=False)
