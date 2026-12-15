"""Private admin dashboard. Local only; every route except login requires a session."""
import hmac
import logging
import re
import secrets
import shutil
import sqlite3
import tempfile
from pathlib import Path
from datetime import datetime, timedelta, timezone

from flask import (Flask, Request, Response, abort, flash, g, redirect, render_template, request, send_file, session,
                   url_for)
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from werkzeug.exceptions import HTTPException

from admin import auth, billing, coverage, leads, onboarding, qualification, services, transfer
from admin.config import AdminSettings, load_settings
from admin.models import (CHECK_ITEMS, CONTACT_STATUSES, ENQUIRY_STATUSES, ONBOARDING, TEAM_TYPES,
                          TERMS_STATUSES, VERIFICATION, AgreementChange, Assignment, Note, Provider,
                          ProviderAgreement, ProviderEvent, EnquiryEvent, Workflow)
from website.config import ConfigError
from website.app.models import Enquiry, EnquiryImage, OtpVerification
from website.app.services import billing as billing_rules, catalog, db as database, distribution, i18n, provider_access
from website.app.services.catalog import PROPERTY_TYPES
from website.app.services.validation import IST, clean_text

log = logging.getLogger("admin")
CSP = ("default-src 'none'; style-src 'self'; img-src 'self'; form-action 'self'; "
       "base-uri 'none'; frame-ancestors 'none'")
SERVICES = ("painting", "plumbing")
PROXY_HEADERS = ("X-Forwarded-For", "X-Forwarded-Host", "X-Real-Ip", "Forwarded")


RESTORE_MAX_BYTES = 1024 ** 3


class AdminRequest(Request):
    """Bodies are tiny (64 KB) except a restore upload, and only once the admin is signed in."""

    @property
    def max_content_length(self):
        return RESTORE_MAX_BYTES if g.get("big_upload") else 64 * 1024

    @max_content_length.setter
    def max_content_length(self, value):  # Flask assigns the config value; ignore it.
        pass


def create_app(settings: AdminSettings | None = None) -> Flask:
    settings = settings or load_settings()
    if settings.db_path.name.lower() == "tnscrap.db":
        raise ValueError("The admin dashboard must never use the scraped-business database.")
    if settings.no_password and not settings.development:
        raise ConfigError("--no-password is only allowed for local development. "
                          "Set ADMIN_ENV=development to use it, or run without it and create "
                          "an admin with: python3 -m admin.manage create-admin USERNAME")
    app = Flask(__name__)
    app.request_class = AdminRequest
    app.config.update(
        SECRET_KEY=settings.secret_key, MAX_CONTENT_LENGTH=64 * 1024,
        SESSION_COOKIE_NAME="homeservices_admin", SESSION_COOKIE_HTTPONLY=True,
        # Chrome and Firefox send Secure cookies to 127.0.0.1 even without HTTPS.
        SESSION_COOKIE_SECURE=True, SESSION_COOKIE_SAMESITE="Strict",
        PERMANENT_SESSION_LIFETIME=timedelta(hours=8))
    database.migrate(settings.db_path)  # Backs the database up before any upgrade.
    engine = database.make_engine(settings.db_path)
    app.extensions["engine"] = engine
    billing_rules.start_up(engine)  # Earlier deliveries count towards free leads; nothing from before billing is charged.
    if settings.no_password:
        log.warning("NO PASSWORD: anyone using this computer can read and change customer enquiries.")
        with Session(engine) as db:
            db.connection(execution_options={"immediate": True})
            auth.local_operator(db)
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
        if settings.no_password and (request.remote_addr not in ("127.0.0.1", "::1")
                                     or any(h in request.headers for h in PROXY_HEADERS)):
            abort(403)  # Open mode is for this computer only, never through a proxy or tunnel.
        if request.endpoint == "backup_validate" and request.method == "POST":
            # Sign-in is checked before the (large) upload body is read at all.
            if not settings.no_password and auth.current_admin(get_db()) is None:
                return redirect(url_for("login"), code=303)
            g.big_upload = True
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

    def billing_terms() -> dict:
        """The pilot terms with the figures filled in from the billing settings, so a recorded agreement matches
        what billing will charge. (A price that is not whole rupees cannot be written in this form: the provider
        accepts it on their provider page instead.)"""
        cfg = billing_rules.get_settings(get_db())
        return {**onboarding.PILOT_TERMS, "free_leads": cfg["free_leads"],
                "price_rupees": cfg["price_paise"] // 100 if cfg["price_paise"] % 100 == 0 else ""}

    @app.template_filter("rupees")
    def rupees(paise):
        return billing_rules.rupees(paise)

    def find_enquiry(reference: str) -> Enquiry:
        enquiry = get_db().scalar(select(Enquiry).where(
            Enquiry.reference_number == reference, Enquiry.status == "submitted"))
        return enquiry or abort(404, "Enquiry not found.")

    def coverage_services(db):
        """Every configured service code, active or not (old enquiries keep theirs)."""
        return [row["code"] for row in coverage.services(db)]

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
        except IntegrityError:  # A database rule refused it (see migrations): never a crash.
            get_db().rollback()
            flash("The database refused this change because it would break a rule. Reload and check.", "error")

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
        counts = services.summary(get_db())
        latest, *_ = services.search(get_db(), {}, 1)
        return render_template("overview.html", counts=counts, total=counts["Total"],
                               rows=latest[:5])

    # Searching uses POST so names and mobile numbers never appear in URLs or access logs.
    @app.route("/enquiries", methods=["GET", "POST"])
    def enquiry_list():
        db = get_db()
        source = request.form if request.method == "POST" else request.args
        filters = {name: source.get(name, "") for name in
                   ("status", "district", "service", "locality", "date_from", "date_to",
                    "verification", "otp")}
        filters["q"] = request.form.get("q", "")
        if filters["verification"] not in services.VERIFICATION_FILTERS:
            filters["verification"] = ""
        if filters["otp"] not in ("yes", "no"):
            filters["otp"] = ""
        filters["locality"] = clean_text(filters["locality"])[:120]
        page = source.get("page", "1")
        page = int(page) if page.isascii() and page.isdigit() and len(page) < 7 else 1
        rows, total, page, pages = services.search(db, filters, page)
        service_names = {row["code"]: row["name"] for row in coverage.services(db)}
        return render_template("enquiries.html", rows=rows, total=total, page=page, pages=pages,
                               filters=filters, statuses=ENQUIRY_STATUSES, counts=services.summary(db),
                               districts=coverage.all_district_names(db), services=list(service_names), service_names=service_names,
                               localities=services.localities(db), label=qualification.label,
                               verification_filters=services.VERIFICATION_FILTERS)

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
                Provider.onboarding_status == "Approved").order_by(Provider.name)):
            if current and current.provider_id == provider.id:
                continue
            problems = services.assignment_problems(enquiry, provider, db)
            if problems:
                ineligible.append((provider, problems))
            else:
                eligible.append((provider, services.area_warning(enquiry, provider)))
        consent_problem = qualification.consent_problem(db, enquiry)
        status = services.status_of(db, enquiry)
        workflow = db.get(Workflow, enquiry.id)
        project = qualification.project_of(db, enquiry)
        checks = qualification.checks_of(db, enquiry)
        checklist = [(key, text, checks.get(key), qualification.check_support(db, enquiry, key))
                     for key, text in qualification.CHECKS]
        return render_template(
            "enquiry.html", e=enquiry, status=status, label=qualification.label,
            statuses=services.next_statuses(db, enquiry), verification=verification,
            enquiry_problem=services.enquiry_problem(db, enquiry), notes=history(Note),
            events=history(EnquiryEvent), assignments=history(Assignment), current=current,
            current_problems=services.assignment_problems(enquiry, current.provider, db) if current else [],
            lead=distribution.distribution_of(db, enquiry.id),
            eligible=eligible, ineligible=ineligible, consent_problem=consent_problem,
            placeholder_consent=bool(consent_problem and "placeholder" in consent_problem),
            withdrawn=bool(consent_problem and "withdrawn" in consent_problem),
            qualification_problems=qualification.qualification_problems(db, enquiry),
            can_qualify=status in qualification.QUALIFY_FROM, checklist=checklist, project=project,
            contacts=qualification.contacts(db, enquiry), dup=qualification.duplicates(db, enquiry),
            follow_up=workflow.follow_up_on if workflow else None,
            reason=workflow.reason if workflow else None,
            painting_types=qualification.PAINTING_TYPES, work_kinds=qualification.WORK_KINDS,
            property_types=PROPERTY_TYPES, methods=qualification.CONTACT_METHODS,
            outcomes=qualification.CONTACT_OUTCOMES, area=qualification.area_text(db),
            now_ist=datetime.now(IST).strftime("%Y-%m-%dT%H:%M"),
            today=datetime.now(IST).date().isoformat())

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
        attempt(lambda: services.set_status(get_db(), enquiry, request.form.get("status", ""), g.admin,
                                            reason=request.form.get("reason", "")), "Status saved.")
        return back(reference)

    def enquiry_action(reference, action, success):
        enquiry = find_enquiry(reference)
        attempt(lambda: action(get_db(), enquiry, request.form, g.admin), success)
        return back(reference)

    @app.post("/enquiries/<reference>/checks")
    def enquiry_checks(reference):
        return enquiry_action(reference, qualification.save_checks, "Checklist saved.")

    @app.post("/enquiries/<reference>/project")
    def enquiry_project(reference):
        return enquiry_action(reference, qualification.save_project, "Project details saved.")

    @app.post("/enquiries/<reference>/contact")
    def enquiry_contact(reference):
        return enquiry_action(reference, qualification.record_contact, "Contact attempt recorded.")

    @app.post("/enquiries/<reference>/follow-up")
    def enquiry_follow_up(reference):
        return enquiry_action(reference, qualification.set_follow_up, "Follow-up saved.")

    @app.post("/enquiries/<reference>/duplicate")
    def enquiry_duplicate(reference):
        return enquiry_action(reference, qualification.review_duplicate, "Duplicate review recorded.")

    @app.post("/enquiries/<reference>/consent-withdrawal")
    def enquiry_consent_withdrawal(reference):
        return enquiry_action(reference, qualification.withdraw_consent, "Consent withdrawal recorded.")

    @app.post("/enquiries/<reference>/qualify")
    def enquiry_qualify(reference):
        return enquiry_action(reference, qualification.qualify, "Enquiry qualified. It is offered to every matching provider: see Lead distribution below.")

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
                "Provider assigned. They have not been messaged: tell them yourself.")
        return back(reference)

    # ---- lead distribution (Phase 4) ---------------------------------------------------------
    @app.get("/leads")
    def lead_list():
        db = get_db()
        state = request.args.get("state", "")
        page = request.args.get("page", "1")
        page = int(page) if page.isascii() and page.isdigit() and len(page) < 7 else 1
        rows, total, page, pages = leads.listing(db, state, page)
        service_names = {row["code"]: row["name"] for row in coverage.services(db)}
        return render_template("leads.html", rows=rows, total=total, page=page, pages=pages, state=state,
                               states=leads.STATES, counts=leads.overview(db), health=leads.health(db),
                               messenger=bool(settings.messenger), service_names=service_names)

    @app.get("/leads/<reference>")
    def lead_detail(reference):
        db = get_db()
        enquiry = find_enquiry(reference)
        return render_template("lead_detail.html", e=enquiry, d=leads.detail(db, enquiry), health=leads.health(db),
                               status=services.status_of(db, enquiry), label=qualification.label)

    @app.post("/leads/<reference>/start")
    def lead_start(reference):
        enquiry = find_enquiry(reference)
        attempt(lambda: leads.start(get_db(), enquiry, request.form, g.admin), "Offered to matching providers.")
        return redirect(url_for("lead_detail", reference=reference), code=303)

    @app.post("/leads/<reference>/withdraw")
    def lead_withdraw(reference):
        enquiry = find_enquiry(reference)
        attempt(lambda: leads.withdraw(get_db(), enquiry, request.form, g.admin), "Lead withdrawn from all providers.")
        return redirect(url_for("lead_detail", reference=reference), code=303)

    @app.post("/providers/<int:ident>/portal-key")
    def provider_portal_key(ident):
        provider = find_provider(ident)
        try:
            key = leads.issue_key(get_db(), provider, g.admin)
            get_db().commit()
            flash(f"Portal key for {provider.name}: {key} . Shown once: give it to the provider now. "
                  "Any earlier key has stopped working.", "ok")
        except services.RuleError as error:
            get_db().rollback()
            flash(str(error), "error")
        return redirect(url_for("provider_detail", ident=ident), code=303)

    @app.post("/providers/<int:ident>/portal-key/revoke")
    def provider_portal_revoke(ident):
        provider = find_provider(ident)
        attempt(lambda: leads.revoke_key(get_db(), provider, g.admin), "Portal access revoked.")
        return redirect(url_for("provider_detail", ident=ident), code=303)

    @app.post("/enquiries/<reference>/unassign")
    def unassign(reference):
        enquiry = find_enquiry(reference)
        attempt(lambda: services.cancel_assignment(
            get_db(), enquiry, request.form.get("reason", ""), g.admin), "Assignment cancelled.")
        return back(reference)


    # ---- coverage and services (no code change needed to add a district, place or service) ----
    @app.get("/coverage")
    def coverage_page():
        db = get_db()
        return render_template("coverage.html", districts=coverage.districts(db), events=coverage.recent_events(db))

    def one_district(code):
        return coverage.district(get_db(), code) or abort(404, "District not found.")

    def one_location(code):
        return coverage.location(get_db(), code) or abort(404, "Place not found.")

    @app.post("/coverage/districts")
    def district_add():
        attempt(lambda: coverage.add_district(get_db(), request.form, g.admin), "District added (switched off).")
        return redirect(url_for("coverage_page"), code=303)

    @app.get("/coverage/<code>")
    def district_page(code):
        db = get_db()
        row = one_district(code)
        return render_template("district.html", d=row, places=coverage.locations(db, row["id"]),
                               kinds=coverage.KINDS)

    @app.post("/coverage/<code>/edit")
    def district_edit(code):
        row = one_district(code)
        attempt(lambda: coverage.edit_district(get_db(), row, request.form, g.admin), "District saved.")
        return redirect(url_for("district_page", code=code), code=303)

    @app.post("/coverage/<code>/active")
    def district_active(code):
        row = one_district(code)
        attempt(lambda: coverage.set_district_active(get_db(), row, request.form, g.admin), "District updated.")
        return redirect(url_for("district_page", code=code), code=303)

    @app.post("/coverage/<code>/places")
    def location_add(code):
        row = one_district(code)
        attempt(lambda: coverage.add_location(get_db(), row, request.form, g.admin), "Place added.")
        return redirect(url_for("district_page", code=code), code=303)

    @app.post("/places/<code>/edit")
    def location_edit(code):
        row = one_location(code)
        attempt(lambda: coverage.edit_location(get_db(), row, request.form, g.admin), "Place saved.")
        return redirect(url_for("district_page", code=row["district_code"]), code=303)

    @app.post("/places/<code>/active")
    def location_active(code):
        row = one_location(code)
        attempt(lambda: coverage.set_location_active(get_db(), row, request.form, g.admin), "Place updated.")
        return redirect(url_for("district_page", code=row["district_code"]), code=303)

    @app.get("/services")
    def service_page():
        db = get_db()
        return render_template("services.html", services=coverage.services(db), events=coverage.recent_events(db))

    @app.post("/services")
    def service_add():
        attempt(lambda: coverage.add_service(get_db(), request.form, g.admin), "Service added (switched off).")
        return redirect(url_for("service_page"), code=303)

    @app.post("/services/<code>/active")
    def service_active(code):
        attempt(lambda: coverage.set_service_active(get_db(), code, request.form, g.admin), "Service updated.")
        return redirect(url_for("service_page"), code=303)

    @app.post("/services/<code>/work-types")
    def work_type_add(code):
        attempt(lambda: coverage.add_work_type(get_db(), code, request.form, g.admin), "Work type added.")
        return redirect(url_for("service_page"), code=303)

    @app.post("/services/<code>/work-types/<work_type>/active")
    def work_type_active(code, work_type):
        attempt(lambda: coverage.set_work_type_active(get_db(), code, work_type, request.form, g.admin),
                "Work type updated.")
        return redirect(url_for("service_page"), code=303)

    # ---- database backup and restore ------------------------------------------------------
    staging = settings.db_path.parent / "restore-staging"

    def purge_staging():
        if staging.is_dir():
            for old in staging.glob("*.zip"):
                if datetime.now().timestamp() - old.stat().st_mtime > 3600:
                    old.unlink(missing_ok=True)

    @app.get("/backup")
    def backup_page():
        purge_staging()
        return render_template("backup.html", status=transfer.read_status(settings.db_path),
                               preview=None, phrase=transfer.CONFIRM_PHRASE)

    @app.post("/backup/export")
    def backup_export():
        get_db().rollback()  # Release this request's own lock; the export only reads anyway.
        name = f"TNlocalpro-backup-{datetime.now():%Y%m%d-%H%M%S}.zip"
        folder = Path(tempfile.mkdtemp(prefix=".download-", dir=settings.db_path.parent))
        target = folder / name
        try:
            manifest = transfer.export_zip(settings.db_path, settings.upload_dir, target,
                                           scraper_db=settings.scraper_db)
        except (transfer.TransferError, OSError, sqlite3.Error) as error:
            shutil.rmtree(folder, ignore_errors=True)
            transfer._record(settings.db_path, "last_export", ok=False,
                             at=datetime.now().isoformat(timespec="seconds"),
                             error=str(error) if isinstance(error, transfer.TransferError) else type(error).__name__)
            flash("The export failed: " + (str(error) if isinstance(error, transfer.TransferError)
                                           else "the database could not be read."), "error")
            return redirect(url_for("backup_page"), code=303)
        transfer._record(settings.db_path, "last_export", ok=True, file=name, bytes=target.stat().st_size,
                         at=datetime.now().isoformat(timespec="seconds"), schema=manifest["schema_version"],
                         photos=manifest["uploads"]["included"],
                         dashboard=len(manifest["databases"]) > 1)
        size = target.stat().st_size

        def stream():  # The private copy is deleted as soon as the download ends (or is abandoned).
            try:
                with target.open("rb") as handle:
                    while chunk := handle.read(1 << 20):
                        yield chunk
            finally:
                shutil.rmtree(folder, ignore_errors=True)

        return Response(stream(), mimetype="application/zip", headers={
            "Content-Disposition": f'attachment; filename="{name}"', "Content-Length": str(size)})

    @app.post("/backup/validate")
    def backup_validate():
        get_db().rollback()
        upload = request.files.get("archive")
        if upload is None or not upload.filename:
            flash("Choose a backup ZIP file.", "error")
            return redirect(url_for("backup_page"), code=303)
        staging.mkdir(parents=True, exist_ok=True, mode=0o700)
        purge_staging()
        token = secrets.token_hex(16)
        path = staging / f"{token}.zip"
        upload.save(path)
        path.chmod(0o600)
        try:
            manifest = transfer.validate_archive(path)
        except transfer.TransferError as error:
            path.unlink(missing_ok=True)
            flash("This archive cannot be restored: " + str(error), "error")
            return redirect(url_for("backup_page"), code=303)
        session["restore_token"] = token
        return render_template("backup.html", status=transfer.read_status(settings.db_path),
                               preview=transfer.summary(manifest), token=token, phrase=transfer.CONFIRM_PHRASE)

    @app.post("/backup/restore")
    def backup_restore():
        token = request.form.get("token", "")
        path = staging / f"{token}.zip"
        if not re.fullmatch(r"[0-9a-f]{32}", token) or not hmac.compare_digest(token, session.get("restore_token", "")) \
                or not path.is_file():
            flash("That restore request has expired. Choose the file again.", "error")
            return redirect(url_for("backup_page"), code=303)
        if request.form.get("understand") != "yes" or request.form.get("phrase", "").strip() != transfer.CONFIRM_PHRASE:
            flash(f"Tick the box and type {transfer.CONFIRM_PHRASE} to confirm.", "error")
            return redirect(url_for("backup_page"), code=303)
        get_db().rollback()  # This request must not hold the write lock the restore needs.
        get_db().close()
        try:
            transfer.restore(path, settings.db_path, settings.upload_dir, scraper_db=settings.scraper_db)
        except transfer.TransferError as error:
            flash("Restore failed and nothing was changed: " + str(error), "error")
            return redirect(url_for("backup_page"), code=303)
        finally:
            path.unlink(missing_ok=True)
            session.pop("restore_token", None)
        engine.dispose()
        session.clear()  # The signed-in user may not exist in the restored database.
        flash("Database restored. Sign in again.", "ok")
        return redirect(url_for("login"), code=303)

    # ---- providers -----------------------------------------------------------------------
    # Searching uses POST so provider names and numbers stay out of URLs and access logs.
    @app.route("/providers", methods=["GET", "POST"])
    def provider_list():
        db = get_db()
        source = request.form if request.method == "POST" else request.args
        filters = {name: source.get(name, "") for name in
                   ("onboarding", "verification", "terms", "district", "locality", "active", "follow_up")}
        filters["q"] = request.form.get("q", "")
        for name, allowed_values in (("onboarding", ONBOARDING), ("verification", VERIFICATION),
                                     ("terms", TERMS_STATUSES), ("active", ("yes", "no")),
                                     ("follow_up", ("due",)), ("district", coverage.all_district_names(get_db()))):
            if filters[name] not in allowed_values:
                filters[name] = ""
        filters["locality"] = clean_text(filters["locality"])[:60]
        page = source.get("page", "1")
        page = int(page) if page.isascii() and page.isdigit() and len(page) < 7 else 1
        rows, total, page, pages = onboarding.search(db, filters, page)
        return render_template(
            "providers.html", providers=rows, total=total, page=page, pages=pages, filters=filters,
            counts=onboarding.summary(db), statuses=ONBOARDING, verifications=VERIFICATION,
            terms_statuses=TERMS_STATUSES, districts=coverage.all_district_names(get_db()),
            localities=onboarding.all_localities(db), today=datetime.now(IST).date())

    def render_provider_form(provider, values=None, error=None):
        return render_template(
            "provider_form.html", p=provider, values=values, error=error, catalog={"districts": coverage.provider_catalog(get_db())},
            contacts=CONTACT_STATUSES, services=SERVICES, painting_types=onboarding.PAINTING_TYPES,
            team_types=TEAM_TYPES), 422 if error else 200

    @app.route("/providers/new", methods=["GET", "POST"])
    def provider_new():
        db = get_db()
        if request.method == "POST":
            try:
                saved = onboarding.save_profile(db, None, request.form, {"districts": coverage.provider_catalog(get_db())}, g.admin)
                db.commit()
                flash("Provider added. Record the contact, then verify them.", "ok")
                return redirect(url_for("provider_detail", ident=saved.id), code=303)
            except services.RuleError as problem:
                db.rollback()
                return render_provider_form(None, request.form, str(problem))
        return render_provider_form(None)

    @app.get("/providers/<int:ident>/edit")
    def provider_edit(ident):
        return render_provider_form(find_provider(ident))

    @app.route("/providers/<int:ident>", methods=["GET", "POST"])
    def provider_detail(ident):
        db = get_db()
        provider = find_provider(ident)
        if request.method == "POST":  # Saving the profile form.
            try:
                onboarding.save_profile(db, provider, request.form, {"districts": coverage.provider_catalog(get_db())}, g.admin)
                db.commit()
                flash("Provider saved.", "ok")
                return redirect(url_for("provider_detail", ident=ident), code=303)
            except services.RuleError as problem:
                db.rollback()
                return render_provider_form(find_provider(ident), request.form, str(problem))
        by_provider = lambda model: db.scalars(select(model).where(
            model.provider_id == ident).order_by(model.id.desc())).all()
        checks = {row.item: row for row in provider.checks}
        checklist = [(key, label, checks.get(key), onboarding._supports(provider, key))
                     for key, label in CHECK_ITEMS]
        assigned = db.execute(select(Assignment, Enquiry.reference_number).join(
            Enquiry, Enquiry.id == Assignment.enquiry_id).where(
            Assignment.provider_id == ident).order_by(Assignment.id.desc())).all()
        return render_template(
            "provider_detail.html", p=provider, checklist=checklist, events=by_provider(ProviderEvent),
            agreements=by_provider(ProviderAgreement), legacy=by_provider(AgreementChange),
            assigned=assigned, moves=onboarding.next_statuses(provider),
            portal=provider_access.status_of(db, ident),
            approval_problems=onboarding.approval_problems(provider),
            eligibility=onboarding.eligibility_problems(provider), terms=billing_terms(),
            no_guarantee=onboarding.NO_GUARANTEE, painting_types=onboarding.PAINTING_TYPES,
            now_ist=datetime.now(IST).strftime("%Y-%m-%dT%H:%M"))

    def provider_action(ident, action, success):
        provider = find_provider(ident)
        attempt(lambda: action(get_db(), provider, request.form, g.admin), success)
        return redirect(url_for("provider_detail", ident=ident), code=303)

    @app.post("/providers/<int:ident>/verification")
    def provider_verification(ident):
        return provider_action(ident, onboarding.save_verification, "Verification saved.")

    @app.post("/providers/<int:ident>/terms")
    def provider_terms(ident):
        return provider_action(ident, onboarding.record_terms, "Commercial terms recorded.")

    @app.post("/providers/<int:ident>/status")
    def provider_status(ident):
        return provider_action(ident, onboarding.move_onboarding, "Onboarding status saved.")

    @app.post("/providers/<int:ident>/active")
    def provider_active(ident):
        return provider_action(ident, onboarding.set_active, "Active setting saved.")

    # ---- billing (Phase 5) ---------------------------------------------------------------
    # Everything here is admin-only (the app's guard signs everyone in first). Providers have no route to
    # any of it: they see their own billing on the website's provider portal and cannot change a status.
    def page_number() -> int:
        raw = request.args.get("page", "1")
        return int(raw) if raw.isascii() and raw.isdigit() and len(raw) < 7 else 1

    def billing_back(ident):
        return redirect(url_for("billing_provider", ident=ident), code=303)

    @app.get("/billing")
    def billing_page():
        db = get_db()
        start, end = billing.clean_date(request.args.get("from", "")), billing.clean_date(request.args.get("to", ""))
        q = clean_text(request.args.get("q", ""))[:60]
        return render_template("billing.html", o=billing.overview(db, start, end), providers=billing.provider_rows(db, q),
                               start=start, end=end, q=q)

    @app.get("/billing/records")
    def billing_records():
        db = get_db()
        provider = request.args.get("provider", "")
        filters = {"provider": provider if provider.isascii() and provider.isdigit() and len(provider) < 12 else "",
                   "status": request.args.get("status", ""), "date_from": billing.clean_date(request.args.get("from", "")),
                   "date_to": billing.clean_date(request.args.get("to", ""))}
        rows, total, page, pages = billing.record_listing(db, filters, page_number())
        names = db.execute(text("SELECT id, name FROM providers ORDER BY name")).all()
        return render_template("billing_records.html", rows=rows, total=total, page=page, pages=pages, f=filters,
                               statuses=billing_rules.STATUSES, names=names)

    @app.get("/billing/records/<reference>")
    def billing_record(reference):
        found = billing.record_detail(get_db(), reference)
        return render_template("billing_record.html", **found) if found else abort(404, "Billing record not found.")

    @app.get("/billing/payments")
    def billing_payments():
        status = request.args.get("status", "Pending Verification")
        rows, total, page, pages = billing.payment_listing(get_db(), status, page_number())
        return render_template("billing_payments.html", rows=rows, total=total, page=page, pages=pages, status=status,
                               statuses=billing.PAYMENT_STATUSES)

    @app.post("/billing/payments/<int:sid>/verify")
    def billing_verify(sid):
        attempt(lambda: billing.verify(get_db(), sid, request.form, g.admin), "Payment verified. The leads are now Paid.")
        return redirect(url_for("billing_payments"), code=303)

    @app.post("/billing/payments/<int:sid>/reject")
    def billing_reject(sid):
        attempt(lambda: billing.reject(get_db(), sid, request.form, g.admin), "Payment rejected. The leads are unpaid again.")
        return redirect(url_for("billing_payments"), code=303)

    @app.get("/billing/payments/<int:sid>/proof")
    def billing_proof(sid):
        try:
            found = billing.proof(get_db(), sid)
        except services.RuleError:
            abort(404)
        if found is None:
            abort(404, "No proof was attached.")
        data, mime = found
        return Response(data, mimetype=mime, headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff",
                                                      "Content-Disposition": "inline", "Content-Security-Policy": "default-src 'none'; img-src 'self'"})

    @app.get("/billing/disputes")
    def billing_disputes():
        status = request.args.get("status", "Open")
        rows, total, page, pages = billing.dispute_listing(get_db(), status, page_number())
        return render_template("billing_disputes.html", rows=rows, total=total, page=page, pages=pages, status=status,
                               statuses=billing.DISPUTE_STATUSES, reasons=billing_rules.DISPUTE_REASONS)

    @app.post("/billing/disputes/<int:did>/decide")
    def billing_dispute_decide(did):
        attempt(lambda: billing.decide_dispute(get_db(), did, request.form, g.admin), "Dispute decided and the provider can see the outcome.")
        return redirect(url_for("billing_disputes"), code=303)

    @app.post("/billing/adjustments/<int:aid>/refund")
    def billing_refund(aid):
        attempt(lambda: billing.refund(get_db(), aid, request.form, g.admin), "Refund recorded.")
        return redirect(url_for("billing_disputes", status="Approved"), code=303)

    @app.get("/billing/providers/<int:ident>")
    def billing_provider(ident):
        found = billing.provider_detail(get_db(), ident)
        return render_template("billing_provider.html", **found) if found else abort(404, "Provider not found.")

    @app.post("/billing/providers/<int:ident>/restrict")
    def billing_restrict(ident):
        find_provider(ident)
        attempt(lambda: billing.restrict(get_db(), ident, request.form, g.admin, True), "Claiming restricted for this provider.")
        return billing_back(ident)

    @app.post("/billing/providers/<int:ident>/restore")
    def billing_restore(ident):
        find_provider(ident)
        attempt(lambda: billing.restrict(get_db(), ident, request.form, g.admin, False), "Claiming restored for this provider.")
        return billing_back(ident)

    @app.post("/billing/providers/<int:ident>/allowance")
    def billing_allowance(ident):
        find_provider(ident)
        attempt(lambda: billing.allowance(get_db(), ident, request.form, g.admin), "Free-lead allowance changed and recorded.")
        return billing_back(ident)

    @app.post("/billing/providers/<int:ident>/record-payment")
    def billing_record_payment(ident):
        find_provider(ident)
        attempt(lambda: billing.record_payment(get_db(), ident, request.form, g.admin), "Payment recorded and verified.")
        return billing_back(ident)

    @app.route("/billing/settings", methods=["GET", "POST"])
    def billing_settings_page():
        if request.method == "POST":
            attempt(lambda: billing.save_settings(get_db(), request.form, g.admin), "Billing settings saved.")
            return redirect(url_for("billing_settings_page"), code=303)
        db = get_db()
        events = db.execute(text("SELECT e.summary, e.created_at, u.username FROM billing_events e LEFT JOIN admin_users u ON u.id = e.admin_id "
                                 "WHERE e.kind = 'SettingsChanged' ORDER BY e.id DESC LIMIT 20")).all()
        return render_template("billing_settings.html", cfg=billing_rules.get_settings(db), events=events, parse=distribution.parse)

    return app
