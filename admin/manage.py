"""Admin accounts, from the local shell only. Passwords are typed at a hidden prompt.

  python3 -m admin.manage create-admin USERNAME
  python3 -m admin.manage reset-password USERNAME
"""
import argparse
import getpass
import sys

from sqlalchemy.orm import Session

from admin import auth
from admin.config import load_settings
from website.app.services import db as database


def main(argv=None, settings=None, ask=getpass.getpass) -> int:
    parser = argparse.ArgumentParser(prog="python3 -m admin.manage")
    parser.add_argument("command", choices=["create-admin", "reset-password"])
    parser.add_argument("username")
    args = parser.parse_args(argv)
    settings = settings or load_settings()
    password = ask(f"New password (at least {auth.MIN_PASSWORD} characters): ")
    if ask("Repeat password: ") != password:
        print("Passwords do not match.", file=sys.stderr)
        return 1
    database.migrate(settings.db_path)
    with Session(database.make_engine(settings.db_path)) as db:
        db.connection(execution_options={"immediate": True})
        try:
            auth.set_password(db, args.username, password, create=args.command == "create-admin")
        except auth.AuthError as error:
            print(error, file=sys.stderr)
            return 1
    print("Done.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
