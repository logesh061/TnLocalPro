from flask import Blueprint, jsonify, request
from sqlalchemy import func, select

from backend.models import CaptureSession, SessionBusiness
from backend.routes.common import body, get_db, int_arg, required_id
from backend.services import captures, ingest
from backend.services.dedupe import find_duplicate
from backend.services.errors import ApiError
from backend.services.normalize import clean_record

bp = Blueprint("captures", __name__, url_prefix="/api/v1")


def _view(s: CaptureSession) -> dict:
    count = get_db().scalar(select(func.count()).where(SessionBusiness.session_id == s.id))
    return {
        "id": s.id, "campaign_id": s.campaign_id, "status": s.status,
        "district": s.campaign.district.name, "search_location": s.search_location.name,
        "search_location_id": s.search_location_id, "service": s.campaign.service.name,
        "search_query": s.search_query, "maps_url": s.maps_url, "saved_count": count,
        "reached_end": s.reached_end, "created_at": s.created_at.isoformat() + "Z",
        "completed_at": s.completed_at.isoformat() + "Z" if s.completed_at else None,
    }


def _authorised(session_id):
    return captures.authorise(get_db(), session_id, request.headers.get("Authorization", ""))


@bp.post("/capture-sessions")
def create():
    data = body()
    session, token = captures.create_session(
        get_db(), required_id(data, "location_id"), required_id(data, "search_phrase_id"))
    result = {**_view(session), "token": token}  # The token is returned only once.
    get_db().commit()
    return jsonify(result), 201


@bp.get("/capture-sessions")
def history():
    query = select(CaptureSession).order_by(CaptureSession.created_at.desc())
    if campaign_id := int_arg("campaign_id"):
        query = query.where(CaptureSession.campaign_id == campaign_id)
    query = query.limit(int_arg("limit", 100, high=500))
    return jsonify([_view(s) for s in get_db().scalars(query)])


@bp.post("/capture-sessions/<session_id>/batches")
def batch(session_id):
    session, data = _authorised(session_id), body()
    receipt = ingest.submit_batch(get_db(), session, data.get("idempotency_key"), data.get("records"))
    get_db().commit()
    return jsonify(receipt)


@bp.post("/capture-sessions/<session_id>/records")
def single(session_id):
    session, data = _authorised(session_id), body()
    receipt = ingest.submit_batch(get_db(), session, data.get("idempotency_key"), [data.get("record")])
    get_db().commit()
    if receipt["rejected"]:
        raise ApiError(receipt["rejected"][0]["error"], 422)
    return jsonify(receipt)


@bp.post("/capture-sessions/<session_id>/finish")
def finish(session_id):
    session, data = _authorised(session_id), body()
    captures.finish(session, data.get("status"), data.get("reached_end"))
    result = _view(session)
    get_db().commit()
    return jsonify(result)


@bp.post("/duplicates/check")
def check_duplicate():
    try:
        data = clean_record(body().get("record"))
    except ValueError as error:
        raise ApiError(str(error)) from error
    business, matched_by = find_duplicate(get_db(), data)
    return jsonify(duplicate=business is not None, matched_by=matched_by,
                   business_id=business.id if business else None)
