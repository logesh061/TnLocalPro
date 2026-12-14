"""Host allowlist, CSRF protection, security headers and keyed hashing."""
import hashlib
import hmac
import secrets

from flask import abort, current_app, request, session

CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; "
       "connect-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'")


def keyed_hash(*parts) -> str:
    key = current_app.config["SECRET_KEY"].encode()
    return hmac.new(key, "\x1f".join(map(str, parts)).encode(), hashlib.sha256).hexdigest()


def client_hash() -> str:
    return keyed_hash("ip", request.remote_addr or "unknown")


def csrf_token() -> str:
    if "csrf" not in session:
        session["csrf"] = secrets.token_urlsafe(32)
    return session["csrf"]


def init_app(app, settings):
    local = {f"127.0.0.1:{settings.port}", f"localhost:{settings.port}"}
    # Development shows OTPs on screen, so it must only ever answer to loopback names.
    allowed = local if settings.development else set(settings.allowed_hosts)

    @app.before_request
    def guard():
        if request.host.lower() not in allowed:
            abort(403)
        if request.method not in ("GET", "HEAD", "OPTIONS"):
            sent = request.form.get("csrf_token", "")
            expected = session.get("csrf", "")
            if not expected or not hmac.compare_digest(sent.encode(), expected.encode()):
                abort(400, "csrf")

    @app.after_request
    def headers(response):
        response.headers["Content-Security-Policy"] = CSP
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "same-origin"
        response.headers["Permissions-Policy"] = "camera=(), geolocation=(), microphone=()"
        if not request.path.startswith("/static/"):
            response.headers["Cache-Control"] = "no-store"  # Pages carry per-visitor data.
        if not settings.development:
            response.headers["Strict-Transport-Security"] = "max-age=31536000"
        return response
