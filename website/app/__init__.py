"""Customer website application factory."""
import logging
from datetime import timedelta, timezone

from flask import Flask, g, render_template, session
from werkzeug.exceptions import HTTPException
from werkzeug.middleware.proxy_fix import ProxyFix

from website import config
from website.app import security
from website.app.routes import enquiry, lead_consent, pages, provider
from website.app.services import billing as billing_service
from website.app.services import catalog, db, i18n, messaging, otp, scheduler
from website.app.services.validation import IST
from website.app.services.enquiries import purge_stale

log = logging.getLogger("website")


def create_app(settings: config.Settings | None = None) -> Flask:
    settings = settings or config.load_settings()
    config.validate(settings)
    sender = otp.make_sender(settings)  # Fails here if production has no SMS provider.
    messenger = messaging.make_messenger(settings)

    app = Flask(__name__, template_folder=str(config.WEBSITE_ROOT / "templates"),
                static_folder=str(config.WEBSITE_ROOT / "static"))
    app.config.update(
        SETTINGS=settings, SECRET_KEY=settings.secret_key,
        MAX_CONTENT_LENGTH=16 * 1024 * 1024,  # Three 5 MB images plus the form.
        MAX_FORM_PARTS=100,  # The enquiry form is the largest public form; the billing form can list up to 40 leads.
        SESSION_COOKIE_NAME="homeservices_session", SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax", SESSION_COOKIE_SECURE=not settings.development,
        PERMANENT_SESSION_LIFETIME=timedelta(hours=24),
    )
    if not settings.development and not settings.trusted_proxies:
        log.warning("WEBSITE_TRUSTED_PROXIES is 0: if a reverse proxy is in front of this app, "
                    "all visitors share the proxy's address and one rate-limit bucket. Set it to "
                    "the number of proxies, and make the app reachable only through them.")
    if settings.trusted_proxies:
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=settings.trusted_proxies,
                                x_proto=settings.trusted_proxies, x_host=0)
    db.migrate(settings.db_path)
    settings.upload_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    app.extensions["engine"] = db.make_engine(settings.db_path)
    billing_service.start_up(app.extensions["engine"])
    app.extensions["otp_sender"] = sender
    app.extensions["messenger"] = messenger
    app.extensions["catalog"] = catalog.load()
    app.extensions["i18n"] = i18n.load()
    security.init_app(app, settings)

    @app.context_processor
    def shared():
        lang = i18n.current_language()
        return {"t": lambda key, **kw: i18n.translate(key, lang, **kw), "lang": lang,
                "settings": settings, "csrf_token": security.csrf_token,
                "attribution_args": session.get("attribution", {})}

    @app.template_filter("rupees")
    def rupees_filter(paise):
        return billing_service.rupees(paise)

    @app.template_filter("ist")
    def ist_filter(value):
        """A stored UTC time (datetime) as Indian time."""
        if not value:
            return "-"
        return value.replace(tzinfo=timezone.utc).astimezone(IST).strftime("%d %b %Y, %H:%M")

    @app.teardown_appcontext
    def close_db(_error):
        if handle := g.pop("db", None):
            handle.close()

    def error_page(code, key):
        return render_template("error.html", message_key=key), code

    @app.errorhandler(HTTPException)
    def http_error(error):
        key = ("error.csrf" if error.description == "csrf" else
               {404: "error.not_found", 413: "error.too_large"}.get(error.code, "error.generic"))
        if error.code == 403:  # Unknown host: render nothing.
            return "Forbidden", 403
        return error_page(error.code, key)

    @app.errorhandler(Exception)
    def unexpected(error):
        # Type only: messages and tracebacks could carry customer input.
        log.error("Unhandled %s", type(error).__name__)
        return error_page(500, "error.generic")

    app.register_blueprint(pages.bp)
    app.register_blueprint(enquiry.bp)
    app.register_blueprint(provider.bp)
    app.register_blueprint(lead_consent.bp)
    purge_stale(app.extensions["engine"], settings)
    if settings.lead_worker:
        app.extensions["lead_worker"] = scheduler.start(app, settings.lead_tick_seconds)
    return app
