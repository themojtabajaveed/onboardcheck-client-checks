"""Test setup. No Companies House key and no network: CH responses are replayed from
tests/fixtures/ch, and the sanctions list is an invented fixture.

Set TEST_DATABASE_URL to run against Postgres; otherwise SQLite in memory.
"""

import json
import os

# Before any app import: test mode (fixed test secret), never demo mode.
os.environ["ONBOARDCHECK_ENV"] = "test"
os.environ.pop("ONBOARDCHECK_DEMO", None)
os.environ.pop("ONBOARDCHECK_SECRET_KEY", None)
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import auth, models  # noqa: F401
from app.ch_client import CompaniesHouseClient, RateLimiter
from app.db import Base
from app.sanctions import screen, uksl

FIXTURES = Path(__file__).parent / "fixtures"
CH = FIXTURES / "ch"
FAKE_UKSL = FIXTURES / "uksl_fake.csv"


def ch_fixture_path(path: str) -> Path | None:
    """Map an API path to a fixture file."""
    parts = path.strip("/").split("/")
    if parts[:2] == ["search", "companies"]:
        return CH / "search_orvane.json"
    if parts[0] == "officers" and len(parts) == 3:
        return CH / "officers" / f"{parts[1]}_appointments.json"
    if parts[0] == "company":
        number = parts[1]
        rest = "/".join(parts[2:])
        name = {
            "": "profile.json",
            "officers": "officers.json",
            "persons-with-significant-control": "pscs.json",
            "persons-with-significant-control-statements": "psc_statements.json",
            "filing-history": "filing_history_address.json",
        }.get(rest)
        return CH / number / name if name else None
    return None


def replay_handler(request: httpx.Request) -> httpx.Response:
    p = ch_fixture_path(request.url.path)
    if p is None or not p.exists():
        return httpx.Response(404, json={"errors": [{"error": "not-found"}]})
    return httpx.Response(200, json=json.loads(p.read_text()))


@pytest.fixture
def ch_client():
    client = CompaniesHouseClient(
        "test-key-not-real",
        transport=httpx.MockTransport(replay_handler),
        limiter=RateLimiter(sleep=lambda s: None),
        sleep=lambda s: None,
    )
    yield client
    client.close()


@pytest.fixture
def db():
    url = os.environ.get("TEST_DATABASE_URL")
    if url:
        engine = create_engine(url)
    else:
        engine = create_engine(
            "sqlite+pysqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine, expire_on_commit=False)()
    screen._cache.clear()
    yield session
    session.close()
    Base.metadata.drop_all(engine)
    engine.dispose()


@pytest.fixture
def fake_list(db):
    snap = uksl.load_file(db, str(FAKE_UKSL), source_url="https://example.invalid/uksl_fake.csv")
    # Pin the download time so rendered output is stable.
    snap.downloaded_at = datetime(2026, 10, 15, 9, 0, tzinfo=UTC)
    db.commit()
    return snap


TEST_PASSWORD = "correct horse battery staple"


@pytest.fixture(autouse=True)
def _reset_ip_throttle():
    auth.ip_throttle.reset()
    yield
    auth.ip_throttle.reset()


@pytest.fixture
def user(db):
    u = models.User(
        username="reviewer",
        display_name="Test Reviewer",
        password_hash=auth.hash_password(TEST_PASSWORD),
    )
    db.add(u)
    db.commit()
    return u


class AppClient:
    """TestClient wrapper that signs in and adds the CSRF token to POSTs, like a browser
    filling in the app's own forms would."""

    def __init__(self, db, ch_client, base_url="http://localhost"):
        from fastapi.testclient import TestClient

        from app.db import get_db
        from app.main import app, get_ch_client

        app.dependency_overrides[get_db] = lambda: db
        app.dependency_overrides[get_ch_client] = lambda: ch_client
        self.raw = TestClient(app, base_url=base_url)

    def login(self, username="reviewer", password=TEST_PASSWORD):
        return login(self.raw, username, password)

    @property
    def csrf(self):
        token = self.raw.cookies.get(auth.SESSION_COOKIE)
        return auth.csrf_for_session(token) if token else ""

    def get(self, *a, **kw):
        return self.raw.get(*a, **kw)

    def post(self, url, data=None, **kw):
        data = dict(data or {})
        data.setdefault("csrf_token", self.csrf)
        return self.raw.post(url, data=data, **kw)


def login_form_token(raw_client, path="/login"):
    import re

    page = raw_client.get(path).text
    return re.search(r'name="csrf_token" value="([^"]+)"', page).group(1)


def login(raw_client, username, password, next_path="/"):
    token = login_form_token(raw_client)
    return raw_client.post(
        "/login",
        data={"username": username, "password": password, "csrf_token": token, "next": next_path},
        follow_redirects=False,
    )


@pytest.fixture
def anon(db, ch_client):
    from app.main import app

    c = AppClient(db, ch_client)
    yield c
    app.dependency_overrides.clear()


@pytest.fixture
def client(anon, user):
    r = anon.login()
    assert r.status_code == 303, r.text
    return anon
