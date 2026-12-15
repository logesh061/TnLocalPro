"""Messages about leads: to providers ("a lead is available") and to customers (the consent request
and its single reminder).

Nothing real is wired in yet, the same as the OTP SMS: register a sender in MESSENGERS and set
WEBSITE_MESSAGING_PROVIDER. A sender is any object with send(mobile, text).

  * Provider messages never contain customer details: only the service and the place.
  * The customer's mobile number and the private consent link are read or built at the moment of
    sending and are never stored (outbox_messages holds only what the message is about).
  * With no sender configured, provider messages are marked "Portal only" (they still see the lead
    when they sign in) and customer messages stay Pending: nobody is told, and the reservation
    simply times out. The admin dashboard says so.
"""
import logging
from datetime import datetime

from sqlalchemy import text
from sqlalchemy.orm import Session

from website.app.models import utcnow
from website.app.services import distribution, i18n
from website.config import ConfigError

log = logging.getLogger("website.messages")
MAX_ATTEMPTS = 3


class DevelopmentMessenger:
    """Writes the message to the log instead of sending it. Development only."""

    def send(self, mobile: str, body: str) -> None:
        log.info("MESSAGE to ******%s: %s", mobile[-4:], body)


MESSENGERS: dict = {"development": lambda settings: DevelopmentMessenger(),
                    "dev": lambda settings: DevelopmentMessenger()}


def make_messenger(settings):
    name = settings.messaging_provider
    if not name:
        return None
    factory = MESSENGERS.get(name)
    if factory is None:
        raise ConfigError(f"WEBSITE_MESSAGING_PROVIDER {name!r} is not a registered messenger.")
    if name in ("development", "dev") and not settings.development:
        raise ConfigError("The development messenger is not allowed in production.")
    return factory(settings)


class Unsendable(Exception):
    pass


def compose(db, message: dict, settings, secret: str) -> tuple[str, str]:
    """(mobile number, text) for one queued message, built from the database right now."""
    info = distribution.lead_summary(db, message["enquiry_id"])
    brand = settings.brand_name
    base = settings.public_url
    if message["to_kind"] == "provider":
        mobile = db.execute(text("SELECT mobile_number FROM providers WHERE id = :p"), {"p": message["provider_id"]}).scalar_one()
        where = f"{info['locality']}, {info['district']}"
        link = f" {base}/provider" if base else " Sign in to your provider page."
        if message["kind"] == "lead_available":
            return mobile, f"{brand}: new {info['service']} lead in {where}. Claim it first, first come first served.{link}"
        return mobile, f"{brand}: the customer agreed to share their details for the {info['service']} lead in {where}.{link}"
    # Customer messages.
    consent = db.execute(text("SELECT c.id, c.nonce, c.outcome, p.name FROM lead_consents c JOIN providers p "
                              "ON p.id = c.provider_id WHERE c.id = :c"), {"c": message["consent_id"]}).mappings().first()
    if consent is None or consent["outcome"] is not None:
        raise Unsendable("The reservation was closed before the message was sent.")
    if not base:
        raise Unsendable("WEBSITE_PUBLIC_URL is not set, so the private link cannot be built.")
    row = db.execute(text("SELECT mobile_number, language, reference_number FROM customer_enquiries WHERE id = :e"),
                     {"e": message["enquiry_id"]}).mappings().one()
    link = f"{base}/lead-consent/{distribution.consent_token(secret, consent['id'], consent['nonce'])}"
    key = "lead.msg.request" if message["kind"] == "consent_request" else "lead.msg.reminder"
    body = i18n.translate(key, row["language"], brand=brand, provider=consent["name"],
                          service=i18n.translate(f"service.{info['service_category']}", row["language"]),
                          reference=row["reference_number"], link=link)
    return row["mobile_number"], body


def deliver_pending(engine, settings, sender, secret: str, limit: int = 50) -> int:
    """Send queued messages. The network call happens outside any database transaction; each
    attempt is claimed first (compare-and-set on `attempts`) so two workers never send twice."""
    sent = 0
    with Session(engine) as db:
        queued = [dict(r) for r in db.execute(text(
            "SELECT * FROM outbox_messages WHERE status IN ('Pending', 'Failed') AND attempts < :m ORDER BY id LIMIT :l"),
            {"m": MAX_ATTEMPTS, "l": limit}).mappings()]
    for message in queued:
        if sender is None and message["to_kind"] == "customer":
            continue  # Stays Pending; nobody can be told yet.
        with Session(engine) as db:
            db.connection(execution_options={"immediate": True})
            if sender is None:
                db.execute(text("UPDATE outbox_messages SET status = 'Portal only' WHERE id = :i AND status = 'Pending'"),
                           {"i": message["id"]})
                db.commit()
                continue
            claimed = db.execute(text("UPDATE outbox_messages SET attempts = attempts + 1 WHERE id = :i AND attempts = :a "
                                      "AND status IN ('Pending', 'Failed')"), {"i": message["id"], "a": message["attempts"]}).rowcount
            db.commit()
        if not claimed:
            continue
        error = None
        try:
            with Session(engine) as db:
                mobile, body = compose(db, message, settings, secret)
            sender.send(mobile, body)
        except Unsendable as problem:
            error, final = str(problem)[:200], True
        except Exception as problem:  # noqa: BLE001 - type only: messages could carry numbers
            error, final = f"Sending failed ({type(problem).__name__})", False
        with Session(engine) as db:
            db.connection(execution_options={"immediate": True})
            if error is None:
                db.execute(text("UPDATE outbox_messages SET status = 'Sent', sent_at = :n, error = NULL WHERE id = :i"),
                           {"i": message["id"], "n": distribution.stamp(utcnow())})
                sent += 1
            else:
                db.execute(text("UPDATE outbox_messages SET status = 'Failed', error = :e, attempts = CASE WHEN :f THEN :m "
                                "ELSE attempts END WHERE id = :i"),
                           {"i": message["id"], "e": error, "f": final, "m": MAX_ATTEMPTS})
            db.commit()
    return sent
