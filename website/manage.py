"""Local enquiry inspection. Never exposed over HTTP.

  python3 -m website.manage list-enquiries [--limit N]
  python3 -m website.manage show-enquiry REFERENCE_NUMBER
  python3 -m website.manage purge-drafts
"""
import argparse
import sys

from sqlalchemy import select
from sqlalchemy.orm import Session

from website import config
from website.app.models import Enquiry
from website.app.services import db as database
from website.app.services.enquiries import purge_stale
from website.app.services.validation import clean_text


def safe(value) -> str:
    """Never let stored text send control sequences to the terminal."""
    return clean_text(str(value)) if value not in (None, "") else "-"


def main(argv=None, settings=None) -> int:
    parser = argparse.ArgumentParser(prog="python3 -m website.manage")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("list-enquiries").add_argument("--limit", type=int, default=50)
    commands.add_parser("show-enquiry").add_argument("reference")
    commands.add_parser("purge-drafts")
    args = parser.parse_args(argv)
    settings = settings or config.load_settings()
    if not settings.db_path.exists():
        print("No enquiry database yet. Start the website first.", file=sys.stderr)
        return 1
    engine = database.make_engine(settings.db_path)
    if args.command == "purge-drafts":
        print(f"Removed {purge_stale(engine, settings)} unfinished draft(s).")
        return 0
    with Session(engine) as db:
        if args.command == "list-enquiries":
            rows = db.scalars(select(Enquiry).where(Enquiry.status == "submitted")
                              .order_by(Enquiry.submitted_at.desc(), Enquiry.id.desc())
                              .limit(max(1, args.limit))).all()
            print(f"{len(rows)} submitted enquiry(ies). Times are UTC. Mobiles are masked.")
            for e in rows:
                print(f"{e.reference_number}  {e.submitted_at:%Y-%m-%d %H:%M}  {e.service_category:8}  "
                      f"{safe(e.location)}, {e.district}  ******{e.mobile_number[-4:]}")
            return 0
        e = db.scalar(select(Enquiry).where(
            Enquiry.reference_number == args.reference.strip().upper(), Enquiry.status == "submitted"))
        if e is None:
            print("No submitted enquiry with that reference.", file=sys.stderr)
            return 1
        for label in ("reference_number", "submitted_at", "full_name", "mobile_number", "district",
                      "location", "location_is_other", "area", "pincode", "service_category",
                      "work_type", "preferred_date", "property_type", "language", "campaign_source",
                      "campaign_medium", "campaign_name", "campaign_content", "fbclid"):
            print(f"{label:18} {safe(getattr(e, label))}")
        print(f"{'description':18} " + "\n                   ".join(
            safe(line) for line in e.description.split("\n")))
        for image in e.images:
            print(f"{'image':18} {settings.upload_dir / image.random_filename} ({image.file_size} bytes)")
        if e.consent:
            print(f"{'consent':18} {e.consent.consent_version} [{e.consent.language}] "
                  f"{e.consent.consent_timestamp:%Y-%m-%d %H:%M} UTC")
            print(f"{'consent_text':18} {safe(e.consent.consent_text)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
