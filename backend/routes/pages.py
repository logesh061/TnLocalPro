"""Dashboard pages. All data is loaded by their scripts from the JSON API."""
from flask import Blueprint, current_app, redirect, render_template, request

bp = Blueprint("pages", __name__)
PAGES = {"/": "capture", "/campaigns": "campaigns", "/leads": "leads", "/manage": "manage"}


def page():
    # The extension bridge only trusts 127.0.0.1, so send "localhost" there.
    if request.host.startswith("localhost:"):
        port = current_app.config["SETTINGS"].port
        return redirect(f"http://127.0.0.1:{port}{request.path}")
    return render_template(f"{PAGES[request.path]}.html", active=request.path)


for _path, _name in PAGES.items():
    bp.add_url_rule(_path, _name, page)
