"""One-time passwords: limits, hashing and a pluggable SMS sender.

To add a real provider, implement send() and register it in PROVIDERS.
Codes are never logged and only their keyed hash is stored.
"""
import secrets
from datetime import timedelta

from sqlalchemy import func, select, update

from website.app.models import OtpVerification, utcnow
from website.app.security import keyed_hash
from website.config import ConfigError, Settings

TTL = timedelta(minutes=5)
COOLDOWN = timedelta(seconds=60)
MAX_ATTEMPTS = 5
PER_MOBILE_HOUR = 5
PER_IP_HOUR = 20
VERIFIED_FOR = timedelta(minutes=30)


class OtpError(Exception):
    def __init__(self, key: str, **values):
        super().__init__(key)
        self.key, self.values = key, values


class DevelopmentSender:
    """DEVELOPMENT ONLY. Sends nothing; holds codes in memory to show on the verify page."""
    development = True

    def __init__(self):
        self.codes: dict[int, str] = {}

    def send(self, mobile: str, code: str, otp_id: int) -> None:
        if len(self.codes) > 500:
            self.codes.clear()
        self.codes[otp_id] = code


PROVIDERS: dict = {}  # name -> factory(settings). No real SMS provider yet.


def make_sender(settings: Settings):
    if settings.development:
        return DevelopmentSender()
    factory = PROVIDERS.get(settings.sms_provider)
    if factory is None:
        raise ConfigError("Production needs a real SMS provider (WEBSITE_SMS_PROVIDER); "
                          "none is implemented yet.")
    return factory(settings)


def latest(db, enquiry) -> OtpVerification | None:
    return db.scalar(select(OtpVerification).where(
        OtpVerification.enquiry_id == enquiry.id,
        OtpVerification.mobile_number == enquiry.mobile_number,
    ).order_by(OtpVerification.id.desc()).limit(1))


def is_verified(db, enquiry) -> bool:
    row = latest(db, enquiry)
    return bool(row and row.verified_at and utcnow() - row.verified_at <= VERIFIED_FOR)


def cooldown_left(db, mobile: str) -> int:
    last = db.scalar(select(func.max(OtpVerification.created_at))
                     .where(OtpVerification.mobile_number == mobile))
    left = (last + COOLDOWN - utcnow()).total_seconds() if last else 0
    return max(0, int(left + 0.999))


def send_code(db, sender, enquiry, ip_hash: str, daily_limit: int) -> None:
    """The caller must hold a write transaction so parallel requests cannot pass the limits."""
    now = utcnow()
    if wait := cooldown_left(db, enquiry.mobile_number):
        raise OtpError("otp.cooldown", seconds=wait)

    def sent_since(since, *where):
        return db.scalar(select(func.count()).select_from(OtpVerification)
                         .where(OtpVerification.created_at > since, *where))

    hour = now - timedelta(hours=1)
    if (sent_since(hour, OtpVerification.mobile_number == enquiry.mobile_number) >= PER_MOBILE_HOUR
            or sent_since(hour, OtpVerification.ip_hash == ip_hash) >= PER_IP_HOUR):
        raise OtpError("otp.rate_limited")
    if sent_since(now - timedelta(days=1)) >= daily_limit:
        raise OtpError("otp.unavailable")

    # Only the newest code may be used.
    db.execute(update(OtpVerification)
               .where(OtpVerification.mobile_number == enquiry.mobile_number,
                      OtpVerification.verified_at.is_(None))
               .values(expires_at=now))
    code = f"{secrets.randbelow(1_000_000):06d}"
    row = OtpVerification(enquiry_id=enquiry.id, mobile_number=enquiry.mobile_number,
                          ip_hash=ip_hash, hashed_code="", expires_at=now + TTL, created_at=now)
    db.add(row)
    db.flush()
    row.hashed_code = keyed_hash("otp", row.id, row.mobile_number, code)
    db.commit()  # Counted against the limits even if delivery fails.
    try:
        sender.send(row.mobile_number, code, row.id)
    except Exception:
        row.expires_at = utcnow()
        db.commit()
        raise OtpError("otp.unavailable") from None


def verify_code(db, enquiry, code: str) -> None:
    row = latest(db, enquiry)
    if not row or row.verified_at or row.expires_at <= utcnow():
        raise OtpError("otp.expired")
    if row.attempts >= MAX_ATTEMPTS:
        raise OtpError("otp.too_many")
    row.attempts += 1
    expected = keyed_hash("otp", row.id, row.mobile_number, code.strip())
    if not secrets.compare_digest(expected, row.hashed_code):
        left = MAX_ATTEMPTS - row.attempts
        db.commit()  # The failed attempt must persist.
        raise OtpError("otp.wrong", left=left) if left else OtpError("otp.too_many")
    row.verified_at = utcnow()
    db.commit()
