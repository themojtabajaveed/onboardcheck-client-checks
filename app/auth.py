"""Sign-in for a single user or a small firm.

* Passwords: argon2id (argon2-cffi defaults).
* Sessions: the cookie holds a random token. The database stores only an HMAC of it,
  keyed with ONBOARDCHECK_SECRET_KEY, so a copy of the database cannot be replayed as
  a cookie. Sessions last SESSION_HOURS and end on sign-out.
* Cookie: HttpOnly, SameSite=Lax, and Secure whenever the request came over HTTPS or the
  host is not localhost.
* CSRF: every POST carries a token derived from the session (HMAC). The sign-in form,
  which has no session yet, uses a double-submit cookie instead.
* Lockout: MAX_FAILED_LOGINS wrong passwords lock the account for LOCKOUT_MINUTES.
  Separately, one IP address may fail IP_MAX_FAILURES times per IP_WINDOW_MINUTES.
* Users are created only with scripts/manage_users.py. There is no sign-up page.
"""

import hashlib
import hmac
import secrets
import threading
import time
from collections import defaultdict, deque
from datetime import UTC, datetime, timedelta

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from fastapi import Depends, HTTPException, Request
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.config import get_secret_key
from app.db import get_db
from app.models import AuditEntry, User, UserSession

SESSION_COOKIE = "oc_session"
LOGIN_CSRF_COOKIE = "oc_login_csrf"
SESSION_HOURS = 8
MIN_PASSWORD_LENGTH = 12
MAX_FAILED_LOGINS = 5
LOCKOUT_MINUTES = 15
IP_MAX_FAILURES = 20
IP_WINDOW_MINUTES = 15
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}

_hasher = PasswordHasher()
# Verified against when the username does not exist, so both paths cost the same.
_DUMMY_HASH = _hasher.hash(secrets.token_urlsafe(16))


class NotAuthenticated(Exception):
    def __init__(self, next_path: str):
        self.next_path = next_path


class LoginRejected(Exception):
    pass


# Passwords ---------------------------------------------------------------------------


def hash_password(password: str) -> str:
    if len(password) < MIN_PASSWORD_LENGTH:
        raise ValueError(f"Password must be at least {MIN_PASSWORD_LENGTH} characters.")
    return _hasher.hash(password)


def verify_password(password_hash: str, password: str) -> bool:
    try:
        return _hasher.verify(password_hash, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


# Tokens ------------------------------------------------------------------------------


def _hmac(purpose: str, value: str) -> str:
    key = get_secret_key().encode()
    return hmac.new(key, f"{purpose}:{value}".encode(), hashlib.sha256).hexdigest()


def token_hash(token: str) -> str:
    return _hmac("session", token)


def csrf_for_session(token: str) -> str:
    return _hmac("csrf", token)


def tokens_match(sent: str | None, expected: str | None) -> bool:
    return bool(sent) and bool(expected) and hmac.compare_digest(str(sent), str(expected))


def cookie_secure(request: Request) -> bool:
    # The scheme check covers a reverse proxy that sends X-Forwarded-Proto but not the
    # browser's Host: the host then looks local, yet the browser is on HTTPS.
    return request.url.scheme == "https" or (request.url.hostname or "") not in LOCAL_HOSTS


def safe_next(path: str | None) -> str:
    """Only same-site relative paths, so ?next= cannot send anyone elsewhere."""
    if (
        path
        and path.startswith("/")
        and not path.startswith("//")
        and "\\" not in path
        # Browsers drop tabs and newlines from URLs, so "/\t/evil.example" can become
        # "//evil.example". Refuse control characters rather than rely on later encoding.
        and all(ch.isprintable() and not ch.isspace() for ch in path)
    ):
        return path
    return "/"


# Per-IP failure limit (in memory, per process) ------------------------------------------


class IPThrottle:
    def __init__(
        self,
        max_failures: int = IP_MAX_FAILURES,
        window_seconds: float = IP_WINDOW_MINUTES * 60,
        clock=time.monotonic,
    ):
        self.max_failures = max_failures
        self.window_seconds = window_seconds
        self._clock = clock
        self._failures: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def _prune(self, ip: str) -> deque[float]:
        q = self._failures[ip]
        now = self._clock()
        while q and now - q[0] >= self.window_seconds:
            q.popleft()
        return q

    def blocked(self, ip: str) -> bool:
        with self._lock:
            return len(self._prune(ip)) >= self.max_failures

    def record_failure(self, ip: str) -> None:
        with self._lock:
            self._prune(ip).append(self._clock())

    def reset(self) -> None:
        with self._lock:
            self._failures.clear()


ip_throttle = IPThrottle()


# Sign-in and sessions -----------------------------------------------------------------


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _aware(dt: datetime | None) -> datetime | None:
    # SQLite returns naive datetimes; everything here is stored in UTC.
    return dt.replace(tzinfo=UTC) if dt is not None and dt.tzinfo is None else dt


FAILED_SIGN_IN_ACTOR = "failed sign-in"


def username_ref(typed: str) -> str:
    """A short keyed reference for text typed in the username box. The audit log stores
    this, never the text itself, so a password typed into the wrong box cannot appear.
    `manage_users.py ref <username>` prints the reference for a known username."""
    return _hmac("username-ref", typed.strip().lower())[:8]


def _failed(db: Session, typed: str, known: bool, reason: str, ip: str) -> None:
    ref = username_ref(typed) if typed else "blank"
    audit(
        db,
        FAILED_SIGN_IN_ACTOR,
        "login_failed",
        f"Username exists: {'yes' if known else 'no'}; typed-username ref {ref}; "
        f"{reason}; from {ip}",
    )


def audit(db: Session, actor: str, action: str, note: str) -> None:
    db.add(AuditEntry(actor=actor[:120], action=action, note=note))


def authenticate(db: Session, username: str, password: str, ip: str) -> User:
    """Return the user, or raise LoginRejected with one message for every failure,
    so the response never says whether the username exists or is locked."""
    username = username.strip().lower()
    user = db.scalars(select(User).where(User.username == username)).first()
    if ip_throttle.blocked(ip):
        _failed(db, username, user is not None, "rate limited", ip)
        db.commit()
        raise LoginRejected("rate_limited")

    now = _utcnow()
    if user is None or not user.is_active:
        verify_password(_DUMMY_HASH, password)
        reason = "unknown user" if user is None else "account disabled"
    elif _aware(user.locked_until) and _aware(user.locked_until) > now:
        verify_password(_DUMMY_HASH, password)
        reason = "account locked"
    elif verify_password(user.password_hash, password):
        user.failed_logins = 0
        user.locked_until = None
        if _hasher.check_needs_rehash(user.password_hash):
            user.password_hash = _hasher.hash(password)
        audit(db, user.username, "login", f"Signed in from {ip}")
        db.commit()
        return user
    else:
        user.failed_logins = (user.failed_logins or 0) + 1
        reason = f"wrong password ({user.failed_logins} in a row)"
        if user.failed_logins >= MAX_FAILED_LOGINS:
            user.locked_until = now + timedelta(minutes=LOCKOUT_MINUTES)
            user.failed_logins = 0
            reason += f"; account locked for {LOCKOUT_MINUTES} minutes"
    ip_throttle.record_failure(ip)
    _failed(db, username, user is not None, reason, ip)
    db.commit()
    raise LoginRejected(reason)


def start_session(db: Session, user: User) -> str:
    token = secrets.token_urlsafe(32)
    db.add(
        UserSession(
            token_hash=token_hash(token),
            user_id=user.id,
            expires_at=_utcnow() + timedelta(hours=SESSION_HOURS),
        )
    )
    db.commit()
    return token


def user_for_token(db: Session, token: str) -> User | None:
    sess = db.scalars(
        select(UserSession).where(UserSession.token_hash == token_hash(token))
    ).first()
    if sess is None:
        return None
    if _aware(sess.expires_at) <= _utcnow() or not sess.user.is_active:
        db.delete(sess)
        db.commit()
        return None
    return sess.user


def end_session(db: Session, token: str) -> None:
    db.execute(delete(UserSession).where(UserSession.token_hash == token_hash(token)))
    db.commit()


def end_all_sessions(db: Session, user: User) -> None:
    db.execute(delete(UserSession).where(UserSession.user_id == user.id))


# FastAPI dependency -------------------------------------------------------------------


async def require_user(request: Request, db: Session = Depends(get_db)) -> User:
    """Every protected route depends on this. It also enforces CSRF on POSTs."""
    token = request.cookies.get(SESSION_COOKIE)
    user = user_for_token(db, token) if token else None
    if user is None:
        path = request.url.path + (f"?{request.url.query}" if request.url.query else "")
        raise NotAuthenticated(path if request.method in SAFE_METHODS else "/")
    request.state.user = user
    request.state.session_token = token
    request.state.csrf_token = csrf_for_session(token)
    if request.method not in SAFE_METHODS:
        form = await request.form()
        if not tokens_match(form.get("csrf_token"), request.state.csrf_token):
            raise HTTPException(403, "Form expired or invalid. Reload the page and try again.")
    return user
