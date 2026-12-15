"""Run the lead worker once (for cron or by hand): python3 -m website.tick"""
import logging
import sys

from website import config
from website.app import create_app
from website.app.services import scheduler

logging.basicConfig(level="INFO", format="%(asctime)s %(levelname)s %(name)s: %(message)s")
try:
    app = create_app(config.load_settings())
except config.ConfigError as error:
    sys.exit(f"Refusing to start: {error}")
with app.app_context():
    print(f"Looked at {scheduler.run_once(app)} open lead(s).")
