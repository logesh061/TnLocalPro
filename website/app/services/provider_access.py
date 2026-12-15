"""How a provider signs in to see leads.

An admin issues a key (shown once, stored only as a SHA-256 hash: it is random, so a hash is
enough). The provider signs in with their registered mobile number and the key. Issuing a new key
or revoking ends every session made with the old one. A provider who is no longer Approved and
active cannot sign in or keep a session, whatever their key.
"""
import hashlib
import hmac
import secrets
from datetime import datetime

from sqlalchemy import text

from website.app.models import utcnow
from website.app.services.distribution import stamp
from website.app.services.validation import normalize_mobile

_DUMMY = hashlib.sha256(b"no such provider").hexdigest()


def _normal(key: str) -> str:
    return "".join(ch for ch in (key or "").upper() if ch.isalnum())[:40]


def _hash(key: str) -> str:
    return hashlib.sha256(_normal(key).encode()).hexdigest()


def issue_key(db, provider_id: int, admin_id: int, now: datetime | None = None) -> str:
    """A new key for this provider (the old one stops working). Returned once; never stored."""
    now = now or utcnow()
    raw = secrets.token_hex(12).upper()
    shown = "TLP-" + "-".join(raw[i:i + 4] for i in range(0, len(raw), 4))
    db.execute(text(
        "INSERT INTO provider_access (provider_id, key_hash, key_hint, generation, issued_by, issued_at) "
        "VALUES (:p, :h, :t, 1, :a, :n) ON CONFLICT (provider_id) DO UPDATE SET key_hash = :h, key_hint = :t, "
        "generation = generation + 1, issued_by = :a, issued_at = :n, revoked_at = NULL, last_login_at = NULL"),
        {"p": provider_id, "h": _hash(shown), "t": shown[-4:], "a": admin_id, "n": stamp(now)})
    return shown


def revoke(db, provider_id: int, now: datetime | None = None) -> bool:
    return bool(db.execute(text("UPDATE provider_access SET revoked_at = :n, generation = generation + 1 "
                                "WHERE provider_id = :p AND revoked_at IS NULL"),
                           {"p": provider_id, "n": stamp(now or utcnow())}).rowcount)


def status_of(db, provider_id: int) -> dict | None:
    row = db.execute(text("SELECT key_hint, issued_at, revoked_at, last_login_at FROM provider_access "
                          "WHERE provider_id = :p"), {"p": provider_id}).mappings().first()
    return dict(row) if row else None


_LOGIN_OK = ("p.onboarding_status = 'Approved' AND p.is_active = 1 AND a.revoked_at IS NULL")


def authenticate(db, mobile: str, key: str, now: datetime | None = None) -> dict | None:
    """The provider and key generation for a correct mobile + key, else None. The same work is done
    whether or not the mobile number is known."""
    number = normalize_mobile(mobile or "")
    row = None
    if number:
        row = db.execute(text(f"SELECT p.id, p.name, a.key_hash, a.generation FROM providers p JOIN provider_access a "
                              f"ON a.provider_id = p.id WHERE p.mobile_number = :m AND {_LOGIN_OK}"), {"m": number}).mappings().first()
    good = hmac.compare_digest(_hash(key), row["key_hash"] if row else _DUMMY)
    if not (row and good):
        return None
    db.execute(text("UPDATE provider_access SET last_login_at = :n WHERE provider_id = :p"),
               {"n": stamp(now or utcnow()), "p": row["id"]})
    return {"id": row["id"], "name": row["name"], "generation": row["generation"]}


def session_provider(db, provider_id: int, generation: int) -> dict | None:
    """The signed-in provider, if their key is still the one the session was made with."""
    row = db.execute(text(f"SELECT p.id, p.name FROM providers p JOIN provider_access a ON a.provider_id = p.id "
                          f"WHERE p.id = :p AND a.generation = :g AND {_LOGIN_OK}"), {"p": provider_id, "g": generation}).mappings().first()
    return dict(row) if row else None
