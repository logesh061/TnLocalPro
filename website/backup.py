"""Back up the customer database and uploaded photos.

  python3 -m website.backup            make a snapshot (run this on a schedule)
  python3 -m website.backup --check    exit 2 if the newest snapshot is missing, stale or damaged

Snapshots go to data/backups/scheduled/ by default. Exit status: 0 ok, 1 backup failed, 2 check failed.
"""
import argparse
import logging
import sys
from datetime import timedelta
from pathlib import Path

from website import config
from website.app.services import backups

LOG_FILE = config.PROJECT_ROOT / "logs" / "backup.log"


def main(argv=None, db_path=None, upload_dir=None, dest=None) -> int:
    parser = argparse.ArgumentParser(prog="python3 -m website.backup")
    parser.add_argument("--check", action="store_true", help="verify the newest snapshot instead")
    parser.add_argument("--keep", type=int, default=backups.KEEP_DEFAULT, help="snapshots to keep")
    parser.add_argument("--max-age-hours", type=int, default=36)
    args = parser.parse_args(argv)
    if args.keep < 1:
        parser.error("--keep must be at least 1")
    settings = config.load_settings()
    db_path = db_path or settings.db_path
    upload_dir = upload_dir or settings.upload_dir
    dest = dest or db_path.parent / "backups" / "scheduled"
    handlers = [logging.StreamHandler()]
    try:
        LOG_FILE.parent.mkdir(exist_ok=True, mode=0o700)
        handlers.append(logging.FileHandler(LOG_FILE))
        LOG_FILE.chmod(0o600)
    except OSError:
        pass  # Still log to the terminal / journal.
    logging.basicConfig(level="INFO", handlers=handlers, force=True,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    if args.check:
        problem = backups.check(dest, timedelta(hours=args.max_age_hours))
        if problem:
            logging.getLogger("backup").error("Backup check failed: %s", problem)
            return 2
        print("Latest backup is recent and intact.")
        return 0
    try:
        backups.run(db_path, upload_dir, dest, args.keep)
    except backups.BackupError:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
