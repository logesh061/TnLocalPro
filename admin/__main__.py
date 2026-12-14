"""Start the private dashboard: python3 -m admin [--no-password]"""
import argparse
import logging
from dataclasses import replace

from admin.app import create_app
from admin.config import load_settings

logging.basicConfig(level="INFO", format="%(asctime)s %(levelname)s %(name)s: %(message)s")
parser = argparse.ArgumentParser(prog="python3 -m admin")
parser.add_argument("--no-password", action="store_true",
                    help="skip login (anyone using this computer gets full access)")
settings = replace(load_settings(), no_password=parser.parse_args().no_password)
create_app(settings).run(host="127.0.0.1", port=settings.port, debug=False)  # Loopback only.
