"""Development server: WEBSITE_ENV=development python3 -m website"""
import logging
import sys

from website import config
from website.app import create_app

logging.basicConfig(level="INFO", format="%(asctime)s %(levelname)s %(name)s: %(message)s")
try:
    settings = config.load_settings()
    app = create_app(settings)
except config.ConfigError as error:
    sys.exit(f"Refusing to start: {error}")
if not settings.development:
    sys.exit("This built-in server is for development only. "
             "Run website.app:create_app() with a production WSGI server.")
print("DEVELOPMENT ONLY: verification codes are shown on screen.")
app.run(host="127.0.0.1", port=settings.port, debug=False)
