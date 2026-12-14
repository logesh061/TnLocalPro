"""Passwords, login throttling and server-checked sessions."""
import time
from datetime import timedelta

from flask import session
from sqlalchemy import delete, func, select
from werkzeug.security import check_password_hash, generate_password_hash

from admin.models import AdminUser, LoginFailure
from website.app.models import utcnow

MIN_PASSWORD = 12
MAX_PASSWORD = 200
WINDOW = timedelta(minutes=15)
PER_USERNAME = 5
OVERALL = 20
IDLE_SECONDS = 30 * 60
ABSOLUTE_SECONDS = 8 * 3600
_DUMMY_HASH = generate_password_hash("no such user")  # Same work for unknown usernames.


class AuthError(Exception):
    pass


def set_password(db, username: str, password: str, create: bool) -> None:
    username = username.strip()
    if not (3 <= len(username) <= 40 and username.replace("_", "").replace(".", "").isalnum()):
        raise AuthError("Username: 3-40 letters, digits, dots or underscores.")
    if not MIN_PASSWORD <= len(password) <= MAX_PASSWORD:
        raise AuthError(f"Password must be {MIN_PASSWORD}-{MAX_PASSWORD} characters.")
    user = db.scalar(select(AdminUser).where(AdminUser.username == username))
    if create:
        if user:
            raise AuthError("That admin already exists. Use reset-password.")
        db.add(AdminUser(username=username, password_hash=generate_password_hash(password)))
    else:
        if not user:
            raise AuthError("No admin with that username.")
        user.password_hash = generate_password_hash(password)
        user.session_version += 1  # Signs out every existing session.
        db.execute(delete(LoginFailure).where(LoginFailure.username_key == username.lower()))
    db.commit()


def login(db, username: str, password: str) -> None:
    """`db` must start in a write transaction: the attempt is counted before it is checked."""
    key = username.strip().lower()[:40]
    since = utcnow() - WINDOW
    db.execute(delete(LoginFailure).where(LoginFailure.created_at < since))
    count = select(func.count()).select_from(LoginFailure)
    if (db.scalar(count.where(LoginFailure.username_key == key)) >= PER_USERNAME
            or db.scalar(count) >= OVERALL):
        db.commit()
        raise AuthError("Too many failed attempts. Wait 15 minutes.")
    attempt = LoginFailure(username_key=key)
    db.add(attempt)
    db.commit()  # Release the write lock before the deliberately slow hash.
    user = db.scalar(select(AdminUser).where(AdminUser.username == key))
    found = (user.id, user.password_hash, user.session_version) if user else None
    db.commit()  # End the read, so the later write cannot hit a stale snapshot.
    ok = check_password_hash(found[1] if found else _DUMMY_HASH, password[:MAX_PASSWORD])
    if not (found and ok):
        raise AuthError("Wrong username or password.")
    db.execute(delete(LoginFailure).where(LoginFailure.username_key == key))
    db.commit()
    session.clear()  # New session and CSRF token: prevents fixation.
    now = int(time.time())
    session.update(admin_id=found[0], version=found[2], started=now, seen=now)


LOCAL_USER = "local-operator"  # The hyphen means no account created by hand can collide.


def local_operator(db) -> AdminUser:
    """Author of changes made in no-password mode. "!" is not a hash, so it cannot log in."""
    user = db.scalar(select(AdminUser).where(AdminUser.username == LOCAL_USER))
    if user is None:
        user = AdminUser(username=LOCAL_USER, password_hash="!")
        db.add(user)
        db.commit()
    return user


def current_admin(db) -> AdminUser | None:
    if "admin_id" not in session:
        return None
    now = int(time.time())
    user = db.get(AdminUser, session["admin_id"])
    if (not user or user.session_version != session.get("version")
            or now - session.get("seen", 0) > IDLE_SECONDS
            or now - session.get("started", 0) > ABSOLUTE_SECONDS):
        session.clear()
        return None
    session["seen"] = now
    return user


def logout(db, user: AdminUser) -> None:
    user.session_version += 1  # A copied cookie stops working too.
    db.commit()
    session.clear()
