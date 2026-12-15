"""Start the private dashboard: python3 -m admin [--no-password]"""
import argparse
import logging
import sys
from dataclasses import replace

from admin.app import create_app
from admin.config import load_settings
from website.config import ConfigError

logging.basicConfig(level="INFO", format="%(asctime)s %(levelname)s %(name)s: %(message)s")
parser = argparse.ArgumentParser(prog="python3 -m admin")
parser.add_argument("--no-password", action="store_true",
                    help="skip login (anyone using this computer gets full access). "
                         "Only allowed with ADMIN_ENV=development.")
try:
    settings = replace(load_settings(), no_password=parser.parse_args().no_password)
    app = create_app(settings)
except ConfigError as error:
    sys.exit(f"Refusing to start: {error}")
app.run(host="127.0.0.1", port=settings.port, debug=False)  # Loopback only.
