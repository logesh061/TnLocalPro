import json

import pytest

from website.app import create_app
from website.app.services import catalog, i18n
from website.config import ConfigError, Settings, WEBSITE_ROOT

from .conftest import BASE


def text(response):
    return response.get_data(as_text=True)


def test_homepage(visitor):
    page = visitor.get("/")
    assert page.status_code == 200
    body = text(page)
    for expected in ("Find Trusted Local Home Service Professionals Near You", "How It Works",
                     "Why Choose Us", "Frequently Asked Questions", "YOUR BRAND NAME",
                     "PHONE NUMBER TO BE CONFIGURED", "EMAIL TO BE CONFIGURED", "DEVELOPMENT ONLY"):
        assert expected in body


@pytest.mark.parametrize("path,headline", [("/painting", "House Painting in Coimbatore"),
                                           ("/plumbing", "Plumbing Services in Coimbatore")])
def test_landing_pages_keep_campaign_parameters(visitor, plumbing, path, headline):
    body = text(visitor.get(path + "?utm_source=facebook&utm_campaign=dec&fbclid=abc"))
    assert headline in body and "utm_source=facebook" in body and "fbclid=abc" in body
    assert visitor.session("attribution") == {
        "utm_source": "facebook", "utm_campaign": "dec", "fbclid": "abc"}


def test_language_switch_and_translations(visitor):
    assert visitor.post("/language", {"lang": "ta", "next": "/painting"}).headers["Location"] == "/painting"
    body = text(visitor.get("/painting"))
    assert 'lang="ta"' in body and "வீட்டுப் பெயிண்டிங்" in body
    visitor.post("/language", {"lang": "en", "next": "/"})
    assert "How It Works" in text(visitor.get("/"))
    assert 'lang="ta"' in text(visitor.get("/?lang=ta"))


def test_language_switch_is_not_an_open_redirect(visitor):
    for target in ("https://evil.example", "//evil.example", "/\\evil.example"):
        assert visitor.post("/language", {"lang": "ta", "next": target}).headers["Location"] == "/"


def test_translation_files_match_and_cover_catalogue():
    tables = {code: json.loads((WEBSITE_ROOT / "i18n" / f"{code}.json").read_text())
              for code in i18n.LANGUAGES}
    assert set(tables["en"]) == set(tables["ta"])
    data = catalog.load()
    for service, codes in data["work_types"].items():
        assert f"service.{service}" in tables["en"]
        assert all(f"work.{code}" in tables["en"] for code in codes)


def test_every_page_renders_without_missing_keys(visitor):
    import re
    keys = set(json.loads((WEBSITE_ROOT / "i18n" / "en.json").read_text()))
    prefixes = {k.split(".")[0] for k in keys}
    for lang in ("en", "ta"):
        for path in ("/", "/painting", "/plumbing", "/enquiry", "/privacy", "/terms", "/nope"):
            body = re.sub(r"<[^>]+>", " ", text(visitor.get(f"{path}?lang={lang}")))
            leaked = [w for w in re.findall(r"\b([a-z]+)\.[a-z0-9_]+(?:\.[a-z0-9_]+)*\b", body)
                      if w in prefixes]
            assert not leaked, (path, lang, leaked)


def test_catalogue_matches_the_exported_locations():
    districts = catalog.load()["districts"]
    assert {k: len(v) for k, v in districts.items()} == {"Coimbatore": 56, "Tiruppur": 31}


def test_security_headers_cookies_and_no_inline_code(app, visitor):
    import re
    response = visitor.get("/enquiry")
    assert "default-src 'none'" in response.headers["Content-Security-Policy"]
    assert response.headers["X-Frame-Options"] == "DENY"
    assert response.headers["Cache-Control"] == "no-store"
    cookie = response.headers["Set-Cookie"]
    assert "HttpOnly" in cookie and "SameSite=Lax" in cookie
    for path in (WEBSITE_ROOT / "templates").glob("*.html"):
        source = path.read_text()
        assert not re.search(r"<style|\sstyle=|\son[a-z]+=|<script(?![^>]*src=)", source), path
        assert "|safe" not in source.replace(" ", ""), path


def test_unknown_host_is_refused(app):
    response = app.test_client().get("/", base_url="http://evil.example")
    assert response.status_code == 403


def test_post_without_csrf_is_refused(visitor):
    visitor.get("/enquiry")
    assert visitor.post("/enquiry", {"full_name": "x"}, csrf=False).status_code == 400
    assert visitor.post("/language", {"lang": "ta", "csrf_token": "wrong"}).status_code == 400


def test_production_refuses_unsafe_configuration(tmp_path):
    base = dict(env="production", db_path=tmp_path / "e.db", upload_dir=tmp_path / "u",
                secret_key="p" * 40, allowed_hosts=("example.test",), brand_name="B",
                contact_phone="1", contact_email="a@example.test")
    for changes in ({}, {"sms_provider": "development"}, {"sms_provider": "unknown"},
                    {"secret_key": "short"}, {"allowed_hosts": ()},
                    {"brand_name": "YOUR BRAND NAME"}):
        with pytest.raises(ConfigError):
            create_app(Settings(**{**base, **changes}))
    assert Settings().env == "production"  # Development must be asked for explicitly.


def test_production_never_shows_codes_and_sets_secure_cookie(tmp_path, monkeypatch):
    from website.app.services import otp
    sent = []

    class Fake:
        def send(self, mobile, code, otp_id):
            sent.append(code)

    monkeypatch.setitem(otp.PROVIDERS, "fake", lambda settings: Fake())
    app = create_app(Settings(
        env="production", db_path=tmp_path / "e.db", upload_dir=tmp_path / "u", secret_key="p" * 40,
        allowed_hosts=("example.test",), sms_provider="fake", brand_name="B", contact_phone="1",
        contact_email="a@example.test"))
    response = app.test_client().get("/enquiry", base_url="https://example.test")
    assert "Secure" in response.headers["Set-Cookie"]
    assert "Strict-Transport-Security" in response.headers
    assert "DEVELOPMENT ONLY" not in text(response)
    assert app.test_client().get("/", base_url=BASE).status_code == 403
