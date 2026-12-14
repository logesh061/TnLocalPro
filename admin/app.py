"""Private admin dashboard. Local only; every route except login requires a session."""
import hmac
import logging
import re
import secrets
from datetime import timedelta, timezone

from flask import (Flask, abort, flash, g, redirect, render_template, request, send_file, session,
                   url_for)
from sqlalchemy import select
from sqlalchemy.orm import Session
from werkzeug.exceptions import HTTPException

from admin import auth, services
from admin.config import AdminSettings, load_settings
from admin.models import (AGREEMENT_STATES, CONTACT_STATUSES, ENQUIRY_STATUSES, AgreementChange,
                          Assignment, Note, Provider, StatusChange)
from website.app.models import Enquiry, EnquiryImage, OtpVerification
from website.app.services import catalog, db as database, i18n
from website.app.services.validation import IST

log = logging.getLogger("admin")
CSP = ("default-src 'none'; style-src 'self'; img-src 'self'; form-action 'self'; "
       "base-uri 'none'; frame-ancestors 'none'")
SERVICES = ("painting", "plumbing")


def create_app(settings: AdminSettings | None = None) -> Flask:
    settings = settings or load_settings()
    if settings.db_path.name.lower() == "tnscrap.db":
        raise ValueError("The admin dashboard must never use the scraped-business database.")
    app = Flask(__name__)
    app.config.update(
        SECRET_KEY=settings.secret_key, MAX_CONTENT_LENGTH=64 * 1024,
        SESSION_COOKIE_NAME="homeservices_admin", SESSION_COOKIE_HTTPONLY=True,
        # Chrome and Firefox send Secure cookies to 127.0.0.1 even without HTTPS.
        SESSION_COOKIE_SECURE=True, SESSION_COOKIE_SAMESITE="Strict",
        PERMANENT_SESSION_LIFETIME=timedelta(hours=8))
    database.migrate(settings.db_path)  # Backs the database up before any upgrade.
    engine = database.make_engine(settings.db_path)
    app.extensions["engine"] = engine
    if settings.no_password:
        log.warning("NO PASSWORD: anyone using this computer can read and change customer enquiries.")
        with Session(engine) as db:
            db.connection(execution_options={"immediate": True})
            auth.local_operator(db)
    cat = catalog.load()
    words = i18n.load()["en"]
    allowed = {f"127.0.0.1:{settings.port}", f"localhost:{settings.port}"}

    def get_db() -> Session:
        if "db" not in g:
            g.db = Session(engine)
            if request.method == "POST":
                g.db.connection(execution_options={"immediate": True})
        return g.db

    def csrf_token() -> str:
        if "csrf" not in session:
            session["csrf"] = secrets.token_urlsafe(32)
        return session["csrf"]

    @app.before_request
    def guard():
        if request.host.lower() not in allowed:
            abort(403)
        if request.method not in ("GET", "HEAD", "OPTIONS"):
            expected = session.get("csrf", "")
            if not expected or not hmac.compare_digest(
                    request.form.get("csrf_token", "").encode(), expected.encode()):
                abort(400, "Your session expired. Reload the page and try again.")
        if settings.no_password:
            if request.endpoint in ("login", "logout"):
                return redirect(url_for("overview"), code=303)
            g.admin = auth.local_operator(get_db())
            return None
        if request.endpoint in ("static", "login"):
            return None
        g.admin = auth.current_admin(get_db())  # Default deny, including unknown URLs.
        if g.admin is None:
            return redirect(url_for("login"), code=303)
        return None

    @app.after_request
    def headers(response):
        response.headers["Content-Security-Policy"] = CSP
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        if request.endpoint != "static":
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.teardown_appcontext
    def close(_error):
        if handle := g.pop("db", None):
            handle.close()

    @app.errorhandler(HTTPException)
    def http_error(error):
        if error.code == 403:
            return "Forbidden", 403
        return render_template("error.html", message=error.description), error.code

    @app.errorhandler(Exception)
    def unexpected(error):
        log.error("Unhandled %s", type(error).__name__)  # Messages could carry customer data.
        return render_template("error.html", message="Something went wrong."), 500

    @app.context_processor
    def shared():
        return {"csrf_token": csrf_token, "admin": g.get("admin"), "no_password": settings.no_password,
                "word": lambda key: words.get(key, key)}

    @app.template_filter("ist")
    def ist(value):
        if not value:
            return "-"
        return value.replace(tzinfo=timezone.utc).astimezone(IST).strftime("%d %b %Y, %H:%M")

    def find_enquiry(reference: str) -> Enquiry:
        enquiry = get_db().scalar(select(Enquiry).where(
            Enquiry.reference_number == reference, Enquiry.status == "submitted"))
        return enquiry or abort(404, "Enquiry not found.")

    def find_provider(ident: int) -> Provider:
        return get_db().get(Provider, ident) or abort(404, "Provider not found.")

    def attempt(action, success: str):
        """Run a rule-checked change; report the outcome on the next page."""
        try:
            action()
            get_db().commit()
            flash(success, "ok")
        except services.RuleError as error:
            get_db().rollback()
            flash(str(error), "error")

    @app.route("/login", methods=["GET", "POST"])
    def login():
        error = None
        if request.method == "POST":
            try:
                auth.login(get_db(), request.form.get("username", ""),
                           request.form.get("password", ""))
                return redirect(url_for("overview"), code=303)
            except auth.AuthError as problem:
                error = str(problem)
        return render_template("login.html", error=error), 401 if error else 200

    @app.post("/logout")
    def logout():
        auth.logout(get_db(), g.admin)
        return redirect(url_for("login"), code=303)

    @app.get("/")
    def overview():
        counts = services.counts(get_db())
        latest, *_ = services.search(get_db(), {}, 1)
        return render_template("overview.html", counts=counts, total=sum(counts.values()),
                               rows=latest[:5])

    # Searching uses POST so names and mobile numbers never appear in URLs or access logs.
    @app.route("/enquiries", methods=["GET", "POST"])
    def enquiry_list():
        source = request.form if request.method == "POST" else request.args
        filters = {name: source.get(name, "") for name in ("status", "district", "service")}
        filters["q"] = request.form.get("q", "")
        page = source.get("page", "1")
        page = int(page) if page.isascii() and page.isdigit() and len(page) < 7 else 1
        rows, total, page, pages = services.search(get_db(), filters, page)
        return render_template("enquiries.html", rows=rows, total=total, page=page, pages=pages,
                               filters=filters, statuses=ENQUIRY_STATUSES,
                               districts=list(cat["districts"]), services=SERVICES)

    @app.get("/enquiries/<reference>")
    def enquiry_detail(reference):
        db = get_db()
        enquiry = find_enquiry(reference)
        verification = db.scalar(select(OtpVerification).where(
            OtpVerification.enquiry_id == enquiry.id,
            OtpVerification.mobile_number == enquiry.mobile_number,
            OtpVerification.verified_at.is_not(None)).order_by(OtpVerification.id.desc()).limit(1))
        history = lambda model: db.scalars(select(model).where(
            model.enquiry_id == enquiry.id).order_by(model.id.desc())).all()
        current = services.active_assignment(db, enquiry)
        eligible, ineligible = [], []
        for provider in db.scalars(select(Provider).where(
                Provider.agreement_state == "Approved").order_by(Provider.name)):
            if current and current.provider_id == provider.id:
                continue
            problems = services.assignment_problems(enquiry, provider)
            if problems:
                ineligible.append((provider, problems))
            else:
                eligible.append((provider, services.area_warning(enquiry, provider)))
        return render_template(
            "enquiry.html", e=enquiry, status=services.status_of(db, enquiry),
            statuses=ENQUIRY_STATUSES, verification=verification, notes=history(Note),
            changes=history(StatusChange), assignments=history(Assignment), current=current,
            current_problems=services.assignment_problems(enquiry, current.provider) if current else [],
            eligible=eligible, ineligible=ineligible,
            consent_problem=services.consent_problem(enquiry),
            placeholder_consent=bool(enquiry.consent
                                     and "YOUR BRAND NAME" in enquiry.consent.consent_text))

    @app.get("/enquiries/<reference>/images/<int:image_id>")
    def enquiry_image(reference, image_id):
        enquiry = find_enquiry(reference)
        image = get_db().get(EnquiryImage, image_id)
        # The photo must belong to the enquiry named in the URL.
        if (not image or image.enquiry_id != enquiry.id
                or not re.fullmatch(r"[0-9a-f]{32}\.(jpg|png|webp)", image.random_filename)):
            abort(404, "Photo not found.")
        path = settings.upload_dir / image.random_filename
        if not path.is_file() or path.is_symlink():
            abort(404, "Photo file is missing.")
        return send_file(path, mimetype=image.mime_type, max_age=0)

    def back(reference):
        return redirect(url_for("enquiry_detail", reference=reference), code=303)

    @app.post("/enquiries/<reference>/status")
    def change_status(reference):
        enquiry = find_enquiry(reference)
        attempt(lambda: services.set_status(get_db(), enquiry, request.form.get("status", ""), g.admin),
                "Status saved.")
        return back(reference)

    @app.post("/enquiries/<reference>/notes")
    def add_note(reference):
        enquiry = find_enquiry(reference)
        attempt(lambda: services.add_note(get_db(), enquiry, request.form.get("body", ""), g.admin),
                "Note added.")
        return back(reference)

    @app.post("/enquiries/<reference>/assign")
    def assign(reference):
        enquiry = find_enquiry(reference)
        raw = request.form.get("provider_id", "")
        if not (raw.isascii() and raw.isdigit() and len(raw) < 12):
            flash("Choose a provider.", "error")
            return back(reference)
        provider = find_provider(int(raw))
        attempt(lambda: services.assign(get_db(), enquiry, provider, request.form, g.admin),
                "Provider assigned. Nobody has been notified.")
        return back(reference)

    @app.post("/enquiries/<reference>/unassign")
    def unassign(reference):
        enquiry = find_enquiry(reference)
        attempt(lambda: services.cancel_assignment(
            get_db(), enquiry, request.form.get("reason", ""), g.admin), "Assignment cancelled.")
        return back(reference)

    @app.get("/providers")
    def provider_list():
        rows = get_db().scalars(select(Provider).order_by(Provider.name)).all()
        return render_template("providers.html", providers=rows)

    @app.route("/providers/new", methods=["GET", "POST"], defaults={"ident": None})
    @app.route("/providers/<int:ident>", methods=["GET", "POST"])
    def provider_form(ident):
        db = get_db()
        provider = find_provider(ident) if ident else None
        error = None
        if request.method == "POST":
            try:
                saved = services.save_provider(db, provider, request.form, cat, g.admin)
                db.commit()
                flash("Provider saved.", "ok")
                return redirect(url_for("provider_form", ident=saved.id), code=303)
            except services.RuleError as problem:
                db.rollback()
                provider = find_provider(ident) if ident else None
                error = str(problem)
        values = request.form if request.method == "POST" else None
        history, assigned = [], []
        if provider:
            history = db.scalars(select(AgreementChange).where(
                AgreementChange.provider_id == provider.id).order_by(AgreementChange.id.desc())).all()
            assigned = db.execute(select(Assignment, Enquiry.reference_number).join(
                Enquiry, Enquiry.id == Assignment.enquiry_id).where(
                Assignment.provider_id == provider.id).order_by(Assignment.id.desc())).all()
        return render_template(
            "provider.html", p=provider, values=values, error=error, history=history,
            assigned=assigned, catalog=cat, states=AGREEMENT_STATES,
            contacts=CONTACT_STATUSES, services=SERVICES), 422 if error else 200

    return app
