from pathlib import Path

import pytest

from backend.app.config import Settings, load_settings
from backend.app.factory import create_app


@pytest.fixture
def client(tmp_path):
    return create_app(Settings(8765, tmp_path / "t.db", "INFO")).test_client()


def test_health(client):
    response = client.get("/api/v1/health", base_url="http://127.0.0.1:8765")
    assert response.status_code == 200
    assert response.get_json() == {"status": "ok", "app": "TnScrap"}


def test_foreign_host_is_rejected(client):
    response = client.get("/api/v1/health", base_url="http://evil.example:8765")
    assert response.status_code == 403


def test_unknown_route_returns_json(client):
    response = client.get("/nope", base_url="http://127.0.0.1:8765")
    assert response.status_code == 404
    assert response.get_json()["error"] == "Not Found"


def test_invalid_port(monkeypatch):
    monkeypatch.setenv("TNSCRAP_PORT", "abc")
    with pytest.raises(ValueError):
        load_settings()


def test_relative_db_path_is_inside_project(monkeypatch):
    monkeypatch.setenv("TNSCRAP_DB_PATH", "data/tnscrap.db")
    root = Path(__file__).resolve().parents[2]
    assert load_settings().db_path == root / "data" / "tnscrap.db"
