"""Request-scoped DB session and input helpers."""
from flask import current_app, g, request
from sqlalchemy.orm import Session

from backend.services.errors import ApiError


def get_db() -> Session:
    if "db" not in g:
        g.db = Session(current_app.extensions["engine"])
        if request.method not in ("GET", "HEAD"):
            g.db.connection(execution_options={"immediate": True})
    return g.db


def body() -> dict:
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        raise ApiError("Send a JSON object")
    return data


def required_text(data: dict, key: str, limit: int) -> str:
    value = data.get(key)
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > limit:
        raise ApiError(f"{key} is required (1-{limit} characters)")
    return " ".join(value.split())


def required_id(data: dict, key: str) -> int:
    value = data.get(key)
    if type(value) is not int or not 0 < value < 2**63:
        raise ApiError(f"{key} must be a positive integer")
    return value


def int_arg(name: str, default=None, low=1, high=2**63 - 1):
    raw = request.args.get(name)
    if raw in (None, ""):
        return default
    if not (raw.isascii() and raw.isdigit() and len(raw) <= 18 and low <= int(raw) <= high):
        raise ApiError(f"{name} must be an integer from {low} to {high}")
    return int(raw)


def find(model, ident):
    row = get_db().get(model, ident)
    if row is None:
        raise ApiError(f"{model.__name__} not found", 404)
    return row
