"""Public pages, language switch and campaign attribution."""
from flask import (Blueprint, current_app, redirect, render_template, request, send_from_directory,
                   session)

from website.app.services import i18n
from website.app.services.enquiries import ATTRIBUTION

bp = Blueprint("pages", __name__)
SERVICES = ("painting", "plumbing")


@bp.before_app_request
def remember_visit():
    if request.method != "GET" or request.endpoint == "static":
        return
    found = {key: "".join(c for c in request.args[key] if c.isprintable())[:500 if key == "fbclid" else 150]
             for key in ATTRIBUTION if request.args.get(key)}
    if found:  # The most recent advertisement click wins.
        session["attribution"] = found
        session.permanent = True
    if request.args.get("lang") in i18n.LANGUAGES:
        session["lang"] = request.args["lang"]


@bp.get("/")
def home():
    return render_template("home.html")


@bp.get("/painting", defaults={"service": "painting"})
@bp.get("/plumbing", defaults={"service": "plumbing"})
def landing(service):
    return render_template("service.html", service=service,
                           work_types=current_app.extensions["catalog"]["work_types"][service])


@bp.get("/privacy", defaults={"page": "privacy"})
@bp.get("/terms", defaults={"page": "terms"})
def legal(page):
    return render_template("legal.html", page=page)


@bp.get("/favicon.ico")
def favicon():
    return send_from_directory(current_app.static_folder, "images/favicon.svg")


@bp.post("/language")
def language():
    if request.form.get("lang") in i18n.LANGUAGES:
        session["lang"] = request.form["lang"]
    target = request.form.get("next", "/")
    # Local paths only: no open redirect.
    allowed = {"/", "/painting", "/plumbing", "/privacy", "/terms", "/enquiry",
               "/enquiry/verify", "/enquiry/consent", "/enquiry/done"}
    path = target.split("?", 1)[0]
    if path == "/enquiry" and request.form.get("service") in SERVICES:
        return redirect(f"/enquiry?service={request.form['service']}")
    return redirect(path if path in allowed else "/", code=303)
