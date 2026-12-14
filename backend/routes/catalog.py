"""Districts, locations, services, search phrases and campaigns.

Rows are deactivated (active: false), never deleted, so capture history stays intact.
"""
from flask import Blueprint, jsonify
from sqlalchemy import select

from backend.models import Campaign, District, Location, SearchPhrase, Service
from backend.routes.common import body, find, get_db, int_arg, required_id, required_text
from backend.services.captures import get_or_create_campaign
from backend.services.errors import ApiError
from backend.services.normalize import text_key

bp = Blueprint("catalog", __name__, url_prefix="/api/v1")

# path: (model, text field, max length, parent field, parent model)
RESOURCES = {
    "districts": (District, "name", 80, None, None),
    "locations": (Location, "name", 120, "district_id", District),
    "services": (Service, "name", 120, None, None),
    "search-phrases": (SearchPhrase, "phrase", 150, "service_id", Service),
}


def _view(row, field, parent):
    data = {"id": row.id, field: getattr(row, field), "active": row.active}
    if parent:
        data[parent] = getattr(row, parent)
    if isinstance(row, District):
        data["state"] = row.state
    return data


def _reject_duplicate(model, field, parent, parent_id, name, own_id=None):
    """"R.S. Puram" and "RS Puram" are the same place, which the DB constraint misses."""
    if not text_key(name):
        raise ApiError(f"{field} needs at least one letter or digit")
    query = select(model)
    if parent:
        query = query.where(getattr(model, parent) == parent_id)
    if any(r.id != own_id and text_key(getattr(r, field)) == text_key(name)
           for r in get_db().scalars(query)):
        raise ApiError("That record already exists.", 409)


def _register(path, model, field, limit, parent, parent_model):
    def list_rows():
        query = select(model).order_by(getattr(model, field))
        if parent and (parent_id := int_arg(parent)):
            query = query.where(getattr(model, parent) == parent_id)
        return jsonify([_view(r, field, parent) for r in get_db().scalars(query)])

    def create():
        data = body()
        values = {field: required_text(data, field, limit)}
        if parent:
            values[parent] = find(parent_model, required_id(data, parent)).id
        _reject_duplicate(model, field, parent, values.get(parent), values[field])
        row = model(**values)
        get_db().add(row)
        get_db().commit()  # A duplicate name raises IntegrityError -> 409.
        return jsonify(_view(row, field, parent)), 201

    def update(ident):
        row, data = find(model, ident), body()
        if not data or set(data) - {field, "active"}:
            raise ApiError(f"Only {field} and active can be changed")
        if field in data:
            name = required_text(data, field, limit)
            _reject_duplicate(model, field, parent, getattr(row, parent) if parent else None,
                              name, row.id)
            setattr(row, field, name)
        if "active" in data:
            if not isinstance(data["active"], bool):
                raise ApiError("active must be true or false")
            row.active = data["active"]
        get_db().commit()
        return jsonify(_view(row, field, parent))

    bp.add_url_rule(f"/{path}", f"list_{path}", list_rows)
    bp.add_url_rule(f"/{path}", f"create_{path}", create, methods=["POST"])
    bp.add_url_rule(f"/{path}/<int:ident>", f"update_{path}", update, methods=["PATCH"])


for _path, _spec in RESOURCES.items():
    _register(_path, *_spec)


def _campaign(c):
    return {"id": c.id, "district_id": c.district_id, "district": c.district.name,
            "service_id": c.service_id, "service": c.service.name}


@bp.get("/campaigns")
def list_campaigns():
    return jsonify([_campaign(c) for c in get_db().scalars(select(Campaign).order_by(Campaign.id))])


@bp.post("/campaigns")
def create_campaign():
    data = body()
    district = find(District, required_id(data, "district_id"))
    service = find(Service, required_id(data, "service_id"))
    campaign, created = get_or_create_campaign(get_db(), district.id, service.id)
    get_db().commit()
    return jsonify(_campaign(campaign)), 201 if created else 200
