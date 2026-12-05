"""Sign-in, sessions, CSRF, lockout, rate limiting, sign-out and the secret key."""

import os
import re
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import auth
from app.config import ConfigError, get_secret_key
from app.main import app
from app.models import AuditEntry, Check, User, UserSession, utcnow
from tests.conftest import TEST_PASSWORD, AppClient, login, login_form_token

GENERIC = "Sign-in failed. Check your username and password."


def actions(db):
    return [(a.actor, a.action) for a in db.scalars(select(AuditEntry).order_by(AuditEntry.id))]


# Every page and API route needs a session ------------------------------------------------


def _all_routes(routes=None):
    """Walk the app's routes, including those inside included routers."""
    for r in app.routes if routes is None else routes:
        inner = getattr(r, "original_router", None)
        if inner is not None:
            yield from _all_routes(inner.routes)
        elif getattr(r, "methods", None):
            yield r


def _routes():
    for r in _all_routes():
        if r.path == "/login":
            continue
        for m in sorted(r.methods - {"HEAD"}):
            yield m, re.sub(r"\{[^}]+\}", "1", r.path)


def test_only_sign_in_is_public():
    from app.main import public

    assert {(r.path, tuple(sorted(r.methods))) for r in public.routes} == {
        ("/login", ("GET",)),
        ("/login", ("POST",)),
    }
    assert len(list(_routes())) >= 12


@pytest.mark.parametrize("method,path", list(_routes()))
def test_every_route_redirects_to_login_without_a_session(anon, method, path):
    r = anon.raw.request(method, path, follow_redirects=False)
    assert r.status_code == 303, (method, path, r.status_code)
    assert r.headers["location"].startswith("/login")


def test_route_list_covers_the_app(anon):
    paths = {p for _, p in _routes()}
    assert {
        "/",
        "/search",
        "/checks",
        "/checks/1",
        "/checks/1/evidence",
        "/hits/1/decision",
        "/checks/1/flags/1/decision",
        "/sanctions/refresh",
        "/activity",
        "/logout",
        "/demo",
    } <= paths


def test_unauthenticated_post_changes_nothing(anon, db):
    anon.raw.post("/checks", data={"company_number": "09999901"}, follow_redirects=False)
    assert db.scalars(select(Check)).first() is None


def test_api_docs_are_switched_off(anon):
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert anon.raw.get(path).status_code == 404


def test_no_sign_up_route(anon):
    for path in ("/signup", "/register", "/users"):
        assert anon.raw.get(path, follow_redirects=False).status_code == 404


def test_next_is_kept_through_sign_in(anon, user):
    r = anon.raw.get("/checks/7/evidence", follow_redirects=False)
    assert r.headers["location"] == "/login?next=/checks/7/evidence"
    r = login(anon.raw, "reviewer", TEST_PASSWORD, next_path="/activity")
    assert r.headers["location"] == "/activity"


@pytest.mark.parametrize(
    "evil",
    [
        "//evil.example/x",
        "https://evil.example",
        "/\\evil.example",
        "/\t/evil.example",
        "/\n/evil.example",
        "/ /evil.example",
        "/x\\..\\evil",
        "javascript:alert(1)",
        "",
    ],
)
def test_next_cannot_redirect_off_site(anon, user, evil):
    r = login(anon.raw, "reviewer", TEST_PASSWORD, next_path=evil)
    assert r.headers["location"] == "/"


# Passwords ---------------------------------------------------------------------------------


def test_safe_next_keeps_ordinary_paths():
    for ok in ("/", "/checks/7/evidence", "/search?q=example%20meadow", "/activity"):
        assert auth.safe_next(ok) == ok


def test_passwords_are_argon2_hashed():
    h = auth.hash_password("a long enough password")
    assert h.startswith("$argon2id$") and "a long enough password" not in h
    assert auth.verify_password(h, "a long enough password")
    assert not auth.verify_password(h, "a long enough passwore")
    assert not auth.verify_password("not-a-hash", "x")


def test_short_password_refused():
    with pytest.raises(ValueError, match="at least 12"):
        auth.hash_password("short")


# Sign-in, cookie, session ------------------------------------------------------------------


def test_sign_in_sets_hardened_cookie_on_localhost(anon, user, db):
    r = anon.login()
    assert r.status_code == 303 and r.headers["location"] == "/"
    cookie = r.headers["set-cookie"].lower()
    assert "oc_session=" in cookie and "httponly" in cookie and "samesite=lax" in cookie
    assert "secure" not in cookie
    assert ("reviewer", "login") in actions(db)


def test_cookie_is_secure_off_localhost(db, ch_client, user):
    c = AppClient(db, ch_client, base_url="https://onboardcheck.office.example")
    try:
        r = c.login()
        session_cookie = [h for h in r.headers.get_list("set-cookie") if "oc_session=" in h][0]
        assert "secure" in session_cookie.lower()
    finally:
        app.dependency_overrides.clear()


def test_cookie_is_secure_over_https_even_when_the_host_looks_local(db, ch_client, user):
    # A reverse proxy that forwards the scheme but not the Host header.
    c = AppClient(db, ch_client, base_url="https://127.0.0.1:8000")
    try:
        r = c.login()
        session_cookie = [h for h in r.headers.get_list("set-cookie") if "oc_session=" in h][0]
        assert "secure" in session_cookie.lower()
    finally:
        app.dependency_overrides.clear()


def test_database_stores_only_a_keyed_hash_of_the_session_token(client, db):
    token = client.raw.cookies.get(auth.SESSION_COOKIE)
    stored = db.scalars(select(UserSession)).one().token_hash
    assert token not in stored and stored == auth.token_hash(token)


def test_signing_in_again_ends_the_previous_session(client, db):
    first = client.raw.cookies.get(auth.SESSION_COOKIE)
    assert login(client.raw, "reviewer", TEST_PASSWORD).status_code == 303
    second = client.raw.cookies.get(auth.SESSION_COOKIE)
    assert first != second  # a fresh token every time: nothing to fixate
    stored = {s.token_hash for s in db.scalars(select(UserSession))}
    assert stored == {auth.token_hash(second)}
    client.raw.cookies.set(auth.SESSION_COOKIE, first)
    assert client.get("/", follow_redirects=False).status_code == 303


def test_a_session_token_chosen_by_an_attacker_is_ignored(anon, user, db):
    anon.raw.cookies.set(auth.SESSION_COOKIE, "attacker-chosen-token")
    r = anon.login()
    assert r.status_code == 303
    issued = re.search(r"oc_session=([^;]+)", r.headers["set-cookie"]).group(1)
    assert issued != "attacker-chosen-token"
    assert {s.token_hash for s in db.scalars(select(UserSession))} == {auth.token_hash(issued)}


def test_wrong_password_and_unknown_user_get_the_same_message(anon, user, db):
    r1 = login(anon.raw, "reviewer", "wrong password here")
    r2 = login(anon.raw, "nobody", "wrong password here")
    assert r1.status_code == r2.status_code == 401
    assert GENERIC in r1.text and GENERIC in r2.text
    failed = [a for a in db.scalars(select(AuditEntry)) if a.action == "login_failed"]
    assert [a.actor for a in failed] == ["failed sign-in", "failed sign-in"]
    assert "Username exists: yes" in failed[0].note and "Username exists: no" in failed[1].note


def test_expired_session_is_refused(client, db):
    sess = db.scalars(select(UserSession)).one()
    sess.expires_at = utcnow() - timedelta(minutes=1)
    db.commit()
    r = client.get("/", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/login")
    assert db.scalars(select(UserSession)).first() is None


def test_disabled_user_cannot_use_an_existing_session(client, db, user):
    user.is_active = False
    db.commit()
    assert client.get("/", follow_redirects=False).status_code == 303


# Lockout and rate limiting -----------------------------------------------------------------


def test_account_locks_after_five_failures_then_unlocks(anon, user, db):
    for _ in range(auth.MAX_FAILED_LOGINS):
        assert login(anon.raw, "reviewer", "wrong password here").status_code == 401
    db.refresh(user)
    assert user.locked_until is not None
    # Correct password is refused while locked, with the same generic message.
    r = login(anon.raw, "reviewer", TEST_PASSWORD)
    assert r.status_code == 401 and GENERIC in r.text
    notes = [a.note for a in db.scalars(select(AuditEntry)) if a.action == "login_failed"]
    assert any("locked" in n for n in notes)
    # Once the lock has passed, sign-in works and the counter is reset.
    user.locked_until = utcnow() - timedelta(seconds=1)
    db.commit()
    assert login(anon.raw, "reviewer", TEST_PASSWORD).status_code == 303
    db.refresh(user)
    assert user.failed_logins == 0 and user.locked_until is None


def test_ip_rate_limit(anon, user, db):
    for i in range(auth.IP_MAX_FAILURES):
        login(anon.raw, f"user{i}", "wrong password here")
    r = login(anon.raw, "reviewer", TEST_PASSWORD)
    assert r.status_code == 429
    assert "Too many failed attempts" in r.text
    assert any("rate limited" in (a.note or "") for a in db.scalars(select(AuditEntry)))


def test_ip_throttle_window_expires():
    now = [0.0]
    t = auth.IPThrottle(max_failures=2, window_seconds=60, clock=lambda: now[0])
    t.record_failure("1.2.3.4")
    t.record_failure("1.2.3.4")
    assert t.blocked("1.2.3.4") and not t.blocked("5.6.7.8")
    now[0] = 61
    assert not t.blocked("1.2.3.4")


# CSRF ----------------------------------------------------------------------------------------


def test_post_without_or_with_wrong_csrf_is_refused(client, db):
    for token in ("", "forged"):
        r = client.raw.post("/checks", data={"company_number": "09999901", "csrf_token": token})
        assert r.status_code == 403
    assert db.scalars(select(Check)).first() is None


def _post_routes():
    return [m_p for m_p in _routes() if m_p[0] == "POST"]


@pytest.mark.parametrize("method,path", _post_routes())
def test_every_post_route_refuses_a_missing_or_forged_csrf_token(client, method, path):
    for token in (None, "", "forged", auth.csrf_for_session("someone-elses-session")):
        data = {"decision": "false_match", "note": "x", "company_number": "09999901"}
        if token is not None:
            data["csrf_token"] = token
        r = client.raw.post(path, data=data, follow_redirects=False)
        assert r.status_code == 403, (path, token, r.status_code)


def test_post_routes_are_all_covered():
    assert len(_post_routes()) >= 6


def test_head_requests_reveal_nothing_without_a_session(anon):
    for path in ("/", "/activity", "/checks/1", "/checks/1/evidence"):
        r = anon.raw.head(path, follow_redirects=False)
        assert r.status_code in (303, 405) and not r.content


def test_activity_page_never_shows_what_was_typed_at_sign_in(anon, user):
    login(anon.raw, "<script>alert(1)</script>", "wrong password here")
    anon.login()
    html = anon.get("/activity").text
    assert "alert(1)" not in html and "script&gt;" not in html


@pytest.mark.parametrize("typed", ["Tr0ub4dor&3-my-real-password", "reviewer"])
def test_text_typed_in_the_username_box_is_never_stored(anon, user, db, typed):
    """A password typed into the username box must not reach the audit log or the page."""
    login(anon.raw, typed, "wrong password here")
    entry = db.scalars(select(AuditEntry).where(AuditEntry.action == "login_failed")).one()
    stored = " ".join(str(v) for v in (entry.actor, entry.action, entry.note))
    assert typed.lower() not in stored.lower() and typed[:3].lower() not in entry.actor.lower()
    assert entry.actor == "failed sign-in"
    known = "yes" if typed == "reviewer" else "no"
    assert f"Username exists: {known}" in entry.note
    assert f"typed-username ref {auth.username_ref(typed)}" in entry.note
    anon.login()
    page = anon.get("/activity").text
    assert typed not in page if typed != "reviewer" else True
    assert auth.username_ref(typed) in page


def test_username_ref_is_short_keyed_and_stable():
    ref = auth.username_ref("Alice ")
    assert ref == auth.username_ref("alice") and len(ref) == 8
    assert ref != auth.username_ref("alicf")
    assert "alice" not in ref


def test_cli_prints_the_ref_for_a_username(cli_db, monkeypatch, capsys):
    _cli(monkeypatch, ["ref", "Reviewer"])
    assert capsys.readouterr().out.strip() == f"typed-username ref {auth.username_ref('reviewer')}"


def test_csrf_token_is_in_every_form(client, fake_list):
    url = client.post(
        "/checks", data={"company_number": "09999901"}, follow_redirects=False
    ).headers["location"]
    for page in ("/", url, "/activity", "/search?q=orvane"):
        html = client.get(page).text
        forms = re.findall(r"<form[^>]*method=\"post\".*?</form>", html, flags=re.S)
        assert forms, page
        for f in forms:
            assert f'name="csrf_token" value="{client.csrf}"' in f, (page, f[:120])


def test_login_form_needs_its_own_csrf_cookie(anon, user):
    token = login_form_token(anon.raw)
    anon.raw.cookies.clear()
    r = anon.raw.post(
        "/login", data={"username": "reviewer", "password": TEST_PASSWORD, "csrf_token": token}
    )
    assert r.status_code == 403


# Sign-out --------------------------------------------------------------------------------------


def test_sign_out_ends_the_session(client, db):
    old_cookie = client.raw.cookies.get(auth.SESSION_COOKIE)
    r = client.post("/logout", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login"
    assert db.scalars(select(UserSession)).first() is None
    assert ("reviewer", "logout") in actions(db)
    # Replaying the old cookie no longer works.
    client.raw.cookies.set(auth.SESSION_COOKIE, old_cookie)
    assert client.get("/", follow_redirects=False).status_code == 303


def test_sign_out_needs_csrf(client, db):
    assert client.raw.post("/logout", data={"csrf_token": "x"}).status_code == 403
    assert db.scalars(select(UserSession)).first() is not None


# Decisions are recorded under the signed-in user ------------------------------------------------


def test_decision_records_signed_in_user_not_a_typed_name(client, db, fake_list):
    url = client.post(
        "/checks", data={"company_number": "09999901"}, follow_redirects=False
    ).headers["location"]
    hit_id = re.search(r'action="/hits/(\d+)/decision"', client.get(url).text).group(1)
    client.post(
        f"/hits/{hit_id}/decision",
        data={
            "decision": "false_match",
            "note": "Different year of birth",
            "reviewer": "Someone Else",
        },
    )
    entry = db.scalars(select(AuditEntry).where(AuditEntry.hit_id == int(hit_id))).one()
    assert entry.actor == "Test Reviewer"


# Security headers --------------------------------------------------------------------------------


def test_security_headers(anon):
    r = anon.raw.get("/login")
    assert r.headers["x-frame-options"] == "DENY"
    assert r.headers["x-content-type-options"] == "nosniff"
    assert "frame-ancestors 'none'" in r.headers["content-security-policy"]
    assert "script-src 'none'" in r.headers["content-security-policy"]
    assert r.headers["cache-control"] == "no-store"


# Secret key ---------------------------------------------------------------------------


def test_secret_key_required_outside_test_mode(monkeypatch):
    monkeypatch.setenv("ONBOARDCHECK_ENV", "production")
    monkeypatch.delenv("ONBOARDCHECK_SECRET_KEY", raising=False)
    with pytest.raises(ConfigError, match="ONBOARDCHECK_SECRET_KEY is not set"):
        get_secret_key()
    # The server refuses to start: the lifespan check raises before serving anything.
    with pytest.raises(ConfigError):
        with TestClient(app):
            pass


def test_short_secret_key_refused(monkeypatch):
    monkeypatch.setenv("ONBOARDCHECK_SECRET_KEY", "too-short")
    with pytest.raises(ConfigError, match="at least 32"):
        get_secret_key()


def test_secret_key_from_environment_is_used(monkeypatch):
    monkeypatch.setenv("ONBOARDCHECK_ENV", "production")
    monkeypatch.setenv("ONBOARDCHECK_SECRET_KEY", "k" * 40)
    assert get_secret_key() == "k" * 40
    with TestClient(app):  # starts normally
        pass


# User management CLI ------------------------------------------------------------------


@pytest.fixture
def cli_db(tmp_path, monkeypatch):
    import app.db as appdb
    from app.db import Base

    monkeypatch.setenv("DATABASE_URL", f"sqlite+pysqlite:///{tmp_path}/cli.db")
    monkeypatch.setattr(appdb, "_engine", None)
    monkeypatch.setattr(appdb, "_SessionLocal", None)
    Base.metadata.create_all(appdb.get_engine())
    yield appdb
    appdb.get_engine().dispose()


def _cli(monkeypatch, argv, stdin=""):
    import io

    from scripts import manage_users

    monkeypatch.setattr("sys.stdin", io.StringIO(stdin))
    return manage_users.main(argv)


def test_cli_creates_user_with_hashed_password(cli_db, monkeypatch, capsys):
    assert (
        _cli(
            monkeypatch,
            ["create", "Alice", "--name", "Alice Example", "--password-stdin"],
            "a long enough password\n",
        )
        == 0
    )
    db = cli_db.get_session()
    u = db.scalars(select(User)).one()
    assert (u.username, u.display_name) == ("alice", "Alice Example")
    assert u.password_hash.startswith("$argon2id$")
    assert "a long enough password" not in capsys.readouterr().out
    with pytest.raises(SystemExit, match="already exists"):
        _cli(monkeypatch, ["create", "alice", "--password-stdin"], "another long password\n")
    with pytest.raises(SystemExit, match="at least 12"):
        _cli(monkeypatch, ["create", "bob", "--password-stdin"], "short\n")


def test_cli_unlock_and_disable(cli_db, monkeypatch):
    _cli(monkeypatch, ["create", "alice", "--password-stdin"], "a long enough password\n")
    db = cli_db.get_session()
    u = db.scalars(select(User)).one()
    u.locked_until, u.failed_logins = utcnow() + timedelta(minutes=10), 3
    db.commit()
    _cli(monkeypatch, ["unlock", "alice"])
    _cli(monkeypatch, ["disable", "alice"])
    db.expire_all()
    u = db.scalars(select(User)).one()
    assert u.locked_until is None and u.failed_logins == 0 and u.is_active is False


def test_cli_list_shows_only_a_current_lock(cli_db, monkeypatch, capsys):
    _cli(monkeypatch, ["create", "alice", "--password-stdin"], "a long enough password\n")
    db = cli_db.get_session()
    u = db.scalars(select(User)).one()
    u.locked_until = utcnow() - timedelta(minutes=1)
    db.commit()
    capsys.readouterr()
    _cli(monkeypatch, ["list"])
    assert "locked" not in capsys.readouterr().out
    u.locked_until = utcnow() + timedelta(minutes=10)
    db.commit()
    _cli(monkeypatch, ["list"])
    assert "locked until" in capsys.readouterr().out


@pytest.mark.skipif(
    not (os.environ.get("TEST_DATABASE_URL") or "").startswith("postgresql"),
    reason="runs the real Alembic migrations, which need Postgres (CI and local Postgres runs)",
)
def test_migration_redacts_usernames_stored_before_milestone_3(monkeypatch):
    from alembic.config import Config
    from sqlalchemy import create_engine, text

    import app.db as appdb
    from alembic import command
    from app.db import Base

    url = os.environ["TEST_DATABASE_URL"]
    engine = create_engine(url)
    Base.metadata.drop_all(engine)
    with engine.begin() as conn:
        conn.execute(text("DROP TABLE IF EXISTS alembic_version"))
    monkeypatch.setenv("DATABASE_URL", url)
    monkeypatch.setattr(appdb, "_engine", None)
    cfg = Config("alembic.ini")
    try:
        command.upgrade(cfg, "2985e7b48fd9")
        with engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO audit_log (actor, action, note, at) VALUES "
                    "('my-secret-password', 'login_failed', "
                    "'wrong password (1 in a row): 1.2.3.4', now()), "
                    "('another typed thing', 'login_failed', NULL, now()), "
                    "('failed sign-in', 'login_failed', 'Username exists: no; new-style row', "
                    "now()), "
                    "('reviewer', 'login', 'Signed in from 1.2.3.4', now()), "
                    "('Test Reviewer', 'decision:false_match', 'DOB differs', now())"
                )
            )

        def rows():
            with engine.begin() as conn:
                return conn.execute(
                    text("SELECT id, actor, action, note FROM audit_log ORDER BY id")
                ).all()

        before = rows()
        command.upgrade(cfg, "head")
        after = rows()
        assert len(after) == len(before)  # nothing deleted
        for b, a in zip(before, after, strict=True):
            if b.action != "login_failed":
                assert a == b  # other entries untouched, byte for byte
        failed = [r for r in after if r.action == "login_failed"]
        assert [r.actor for r in failed] == ["failed sign-in"] * 3
        assert failed[0].note == "wrong password (1 in a row): 1.2.3.4 (typed username removed)"
        assert failed[1].note == "typed username removed"  # had no note: still recorded
        assert failed[2].note == "Username exists: no; new-style row"  # new rows untouched
        assert not any("my-secret-password" in " ".join(map(str, r)) for r in after)
        assert not any("another typed thing" in " ".join(map(str, r)) for r in after)

        # Idempotent: down one step (a no-op by design) and up again changes nothing.
        command.downgrade(cfg, "2985e7b48fd9")
        assert rows() == after
        command.upgrade(cfg, "head")
        assert rows() == after
    finally:
        command.downgrade(cfg, "base")
        engine.dispose()


def test_cli_ref_without_a_secret_key_explains_itself(cli_db, monkeypatch):
    monkeypatch.setenv("ONBOARDCHECK_ENV", "production")
    monkeypatch.delenv("ONBOARDCHECK_SECRET_KEY", raising=False)
    with pytest.raises(SystemExit, match="ONBOARDCHECK_SECRET_KEY is not set"):
        _cli(monkeypatch, ["ref", "alice"])
