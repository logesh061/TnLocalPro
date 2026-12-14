"""Flask application factory."""
import logging

from flask import Flask, abort, g, jsonify, request
from sqlalchemy.exc import IntegrityError
from werkzeug.exceptions import HTTPException

from backend.app.config import PROJECT_ROOT, Settings, load_settings
from backend.routes import captures, catalog, health, leads, pages
from backend.services.db import make_engine, migrate
from backend.services.errors import ApiError

CLIENT_HEADER = "X-TnScrap-Client"


def create_app(settings: Settings | None = None) -> Flask:
    settings = settings or load_settings()
    logging.basicConfig(level=settings.log_level,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    app = Flask(__name__,
                template_folder=str(PROJECT_ROOT / "dashboard" / "templates"),
                static_folder=str(PROJECT_ROOT / "dashboard" / "static"))
    app.config.update(SETTINGS=settings, MAX_CONTENT_LENGTH=2 * 1024 * 1024)
    migrate(settings.db_path)
    app.extensions["engine"] = make_engine(settings.db_path)
    allowed_hosts = {f"127.0.0.1:{settings.port}", f"localhost:{settings.port}"}

    @app.before_request
    def guard():
        # Blocks DNS-rebinding: a hostile site resolving its name to 127.0.0.1.
        if request.host not in allowed_hosts:
            abort(403, "Host not allowed.")
        # Blocks CSRF: other sites cannot add a custom header without a CORS preflight,
        # and no CORS permission is ever granted.
        if request.method not in ("GET", "HEAD", "OPTIONS") and not request.headers.get(CLIENT_HEADER):
            abort(403, f"Missing {CLIENT_HEADER} header.")

    @app.teardown_appcontext
    def close_db(_error):
        if db := g.pop("db", None):
            db.close()  # Rolls back anything not committed.

    @app.errorhandler(ApiError)
    def api_error(error):
        return jsonify(error="Request rejected", detail=error.detail), error.status

    @app.errorhandler(IntegrityError)
    def conflict(error):
        app.logger.info("Integrity conflict: %s", error.orig)
        return jsonify(error="Conflict", detail="That record already exists."), 409

    @app.errorhandler(HTTPException)
    def http_error(error):
        return jsonify(error=error.name, detail=error.description), error.code

    @app.errorhandler(Exception)
    def unexpected(error):
        app.logger.exception("Unhandled error")
        return jsonify(error="Internal Server Error", detail="See the server log."), 500

    @app.after_request
    def security_headers(response):
        # No inline script or style, no third parties, and no framing (clickjacking).
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; img-src 'self' data:; object-src 'none'; base-uri 'none'; "
            "form-action 'self'; frame-ancestors 'none'")
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        if request.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    for module in (health, catalog, captures, leads, pages):
        app.register_blueprint(module.bp)
    return app
