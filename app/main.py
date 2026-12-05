import secrets
from contextlib import asynccontextmanager
from urllib.parse import quote

from fastapi import APIRouter, Depends, FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import auth
from app.ch_client import CompaniesHouseClient, CompaniesHouseError, process_limiter
from app.config import get_secret_key, get_settings
from app.db import get_db
from app.evidence import (
    FLAG_DECISIONS,
    build_context,
    create_check,
    latest_screening,
    needs_flag_review,
)
from app.models import AuditEntry, Check, FlagReview, Hit, User, utcnow
from app.risk import RULES_BY_CODE, evaluate
from app.sanctions import screen, uksl
from app.web import Paged, templates

LIST_PAGE_SIZE = 500  # rows per page on screen; nothing is dropped
ACTIVITY_PAGE_SIZE = 200
CHECKS_PAGE_SIZE = 50
SEARCH_PAGE_SIZE = 20


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Both raise ConfigError, so the server refuses to start without a key, or with a
    # demo database that is the real one.
    get_secret_key()
    get_settings()
    yield


# No /docs, /redoc or /openapi.json: they would be reachable without signing in.
app = FastAPI(
    title="OnboardCheck", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None
)

SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "same-origin",
    "Cache-Control": "no-store",
    "Content-Security-Policy": (
        "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
        "script-src 'none'; frame-ancestors 'none'; form-action 'self'; base-uri 'none'"
    ),
}


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    for name, value in SECURITY_HEADERS.items():
        response.headers.setdefault(name, value)
    return response


@app.exception_handler(auth.NotAuthenticated)
async def to_login(request: Request, exc: auth.NotAuthenticated):
    target = "/login" if exc.next_path == "/" else f"/login?next={quote(exc.next_path)}"
    return RedirectResponse(target, status_code=303)


public = APIRouter()
protected = APIRouter(dependencies=[Depends(auth.require_user)])


def get_ch_client():
    settings = get_settings()
    if settings.demo_mode:
        from app.demo import DemoCompaniesHouseClient

        client = DemoCompaniesHouseClient()
    elif settings.companies_house_api_key:
        client = CompaniesHouseClient(settings.companies_house_api_key, limiter=process_limiter)
    else:
        yield None
        return
    try:
        yield client
    finally:
        client.close()


# Sign-in --------------------------------------------------------------------------------


def _login_page(request: Request, next_path: str, error: str | None = None, status: int = 200):
    token = secrets.token_urlsafe(32)
    response = templates.TemplateResponse(
        request,
        "login.html",
        {"login_csrf": token, "next": auth.safe_next(next_path), "error": error},
        status_code=status,
    )
    response.set_cookie(
        auth.LOGIN_CSRF_COOKIE,
        token,
        httponly=True,
        samesite="lax",
        secure=auth.cookie_secure(request),
        max_age=3600,
        path="/login",
    )
    return response


@public.get("/login", response_class=HTMLResponse)
def login_form(request: Request, next: str = "/"):
    return _login_page(request, next)


@public.post("/login")
def login(
    request: Request,
    username: str = Form(""),
    password: str = Form(""),
    csrf_token: str = Form(""),
    next: str = Form("/"),
    db: Session = Depends(get_db),
):
    if not auth.tokens_match(csrf_token, request.cookies.get(auth.LOGIN_CSRF_COOKIE)):
        return _login_page(request, next, "The form expired. Please try again.", 403)
    ip = request.client.host if request.client else "unknown"
    try:
        user = auth.authenticate(db, username, password, ip)
    except auth.LoginRejected as e:
        if str(e) == "rate_limited":
            return _login_page(
                request,
                next,
                "Too many failed attempts from this address. "
                f"Wait {auth.IP_WINDOW_MINUTES} minutes and try again.",
                429,
            )
        return _login_page(
            request,
            next,
            "Sign-in failed. Check your username and password. After "
            f"{auth.MAX_FAILED_LOGINS} failed attempts an account is locked for "
            f"{auth.LOCKOUT_MINUTES} minutes.",
            401,
        )
    previous = request.cookies.get(auth.SESSION_COOKIE)
    if previous:  # whoever signed in before on this browser is signed out, server-side too
        auth.end_session(db, previous)
    token = auth.start_session(db, user)
    response = RedirectResponse(auth.safe_next(next), status_code=303)
    response.set_cookie(
        auth.SESSION_COOKIE,
        token,
        httponly=True,
        samesite="lax",
        secure=auth.cookie_secure(request),
        max_age=auth.SESSION_HOURS * 3600,
        path="/",
    )
    response.delete_cookie(auth.LOGIN_CSRF_COOKIE, path="/login")
    return response


@protected.post("/logout")
def logout(
    request: Request, db: Session = Depends(get_db), user: User = Depends(auth.require_user)
):
    auth.end_session(db, request.state.session_token)
    auth.audit(db, user.username, "logout", "Signed out")
    db.commit()
    response = RedirectResponse("/login", status_code=303)
    response.delete_cookie(auth.SESSION_COOKIE, path="/")
    return response


# Checks ---------------------------------------------------------------------------------


def _home(
    request: Request, db: Session, error: str | None = None, status_code: int = 200, page: int = 1
):
    settings = get_settings()
    total = db.scalar(select(func.count()).select_from(Check))
    page = Paged.clamp(page, CHECKS_PAGE_SIZE, total)
    checks = Paged(
        list(
            db.scalars(
                select(Check)
                .order_by(Check.id.desc())
                .offset((page - 1) * CHECKS_PAGE_SIZE)
                .limit(CHECKS_PAGE_SIZE)
            )
        ),
        page,
        CHECKS_PAGE_SIZE,
        request,
        "page",
        total=total,
    )
    return templates.TemplateResponse(
        request,
        "index.html",
        {
            "checks": checks,
            "snapshot": uksl.current_list(db),
            "error": error,
            "threshold": settings.match_threshold,
            "has_key": bool(settings.companies_house_api_key) or settings.demo_mode,
        },
        status_code=status_code,
    )


@protected.get("/", response_class=HTMLResponse)
def home(request: Request, page: int = 1, db: Session = Depends(get_db)):
    return _home(request, db, page=page)


@protected.get("/search", response_class=HTMLResponse)
def search(
    request: Request,
    q: str,
    page: int = 1,
    db: Session = Depends(get_db),
    client: CompaniesHouseClient | None = Depends(get_ch_client),
):
    q = q.strip()
    if not q:
        return RedirectResponse("/", status_code=303)
    if client is None:
        return _home(request, db, "COMPANIES_HOUSE_API_KEY is not set.", 503)
    page = max(1, page)
    try:
        result = client.search_companies(
            q, items_per_page=SEARCH_PAGE_SIZE, start_index=(page - 1) * SEARCH_PAGE_SIZE
        )
    except CompaniesHouseError as e:
        return _home(request, db, str(e), 502)
    data = result.data or {}
    items = data.get("items") or []
    # Companies House gives the total; show where these results sit in it, with links on.
    total = int(data.get("total_results") or 0)
    total = max(total, (page - 1) * SEARCH_PAGE_SIZE + len(items))
    paged = Paged(items, page, SEARCH_PAGE_SIZE, request, "page", total=total)
    return templates.TemplateResponse(
        request, "search.html", {"q": q, "items": paged, "fetched": result}
    )


@protected.post("/checks")
def new_check(
    request: Request,
    company_number: str = Form(...),
    db: Session = Depends(get_db),
    client: CompaniesHouseClient | None = Depends(get_ch_client),
    user: User = Depends(auth.require_user),
):
    if client is None:
        return _home(request, db, "COMPANIES_HOUSE_API_KEY is not set.", 503)
    try:
        check = create_check(db, client, company_number, user.display_name)
    except CompaniesHouseError as e:
        db.rollback()
        return _home(request, db, str(e), 502)
    return RedirectResponse(f"/checks/{check.id}", status_code=303)


def _get_check(db: Session, check_id: int) -> Check:
    check = db.get(Check, check_id)
    if check is None:
        raise HTTPException(404, "Check not found")
    return check


@protected.get("/checks/{check_id}", response_class=HTMLResponse)
def review(
    request: Request,
    check_id: int,
    error: str | None = None,
    officers_page: int = 1,
    pscs_page: int = 1,
    db: Session = Depends(get_db),
):
    ctx = build_context(_get_check(db, check_id))
    ctx["error"] = error
    # The review screen pages long lists; the printable pack always lists every row.
    ctx["officers_paged"] = Paged(
        ctx["officers"], officers_page, LIST_PAGE_SIZE, request, "officers_page"
    )
    ctx["pscs_paged"] = Paged(ctx["pscs"], pscs_page, LIST_PAGE_SIZE, request, "pscs_page")
    return templates.TemplateResponse(request, "check.html", ctx)


@protected.get("/checks/{check_id}/evidence", response_class=HTMLResponse)
def evidence(request: Request, check_id: int, db: Session = Depends(get_db)):
    return templates.TemplateResponse(
        request, "evidence.html", build_context(_get_check(db, check_id))
    )


@protected.post("/checks/{check_id}/screen")
def rescreen(check_id: int, db: Session = Depends(get_db), user: User = Depends(auth.require_user)):
    check = _get_check(db, check_id)
    snapshot = uksl.current_list(db)
    if snapshot is None:
        return RedirectResponse(
            f"/checks/{check_id}?error={quote('No sanctions list loaded')}", status_code=303
        )
    screen.run_screening(db, check, snapshot, get_settings().match_threshold, user.display_name)
    return RedirectResponse(f"/checks/{check_id}", status_code=303)


@protected.post("/hits/{hit_id}/decision")
def decide(
    hit_id: int,
    decision: str = Form(...),
    note: str = Form(""),
    db: Session = Depends(get_db),
    user: User = Depends(auth.require_user),
):
    hit = db.get(Hit, hit_id)
    if hit is None:
        raise HTTPException(404, "Hit not found")
    check_id = hit.screening.check_id
    if latest_screening(hit.screening.check).id != hit.screening_id:
        raise HTTPException(409, "This hit belongs to an earlier screening run")
    try:
        screen.record_decision(db, hit, decision, user.display_name, note)
    except ValueError as e:
        return RedirectResponse(
            f"/checks/{check_id}?error={quote(str(e))}#hit-{hit_id}", status_code=303
        )
    return RedirectResponse(f"/checks/{check_id}#hit-{hit_id}", status_code=303)


@protected.post("/checks/{check_id}/flags/{rule_code}/decision")
def decide_flag(
    check_id: int,
    rule_code: str,
    decision: str = Form(...),
    note: str = Form(""),
    db: Session = Depends(get_db),
    user: User = Depends(auth.require_user),
):
    check = _get_check(db, check_id)
    if rule_code not in RULES_BY_CODE:
        raise HTTPException(404, "Unknown rule")
    flag = next(f for f in evaluate(check, latest_screening(check)) if f.rule.code == rule_code)
    if not needs_flag_review(flag):
        raise HTTPException(409, "This rule has no flag or Check to decide on this company")
    anchor = f"#flag-{rule_code}"
    if decision not in FLAG_DECISIONS or not note.strip():
        msg = quote("Choose a decision and write the reason for it.")
        return RedirectResponse(f"/checks/{check_id}?error={msg}{anchor}", status_code=303)
    review = FlagReview(
        check_id=check.id,
        rule_code=rule_code,
        decision=decision,
        note=note.strip(),
        reviewer=user.display_name,
        decided_at=utcnow(),
    )
    check.flag_reviews.append(review)  # via the relationship, so it is visible at once
    db.add(
        AuditEntry(
            check=check,
            actor=user.display_name,
            action=f"flag:{rule_code}:{decision}",
            note=review.note,
            at=review.decided_at,
        )
    )
    db.commit()
    return RedirectResponse(f"/checks/{check_id}{anchor}", status_code=303)


@protected.post("/sanctions/refresh")
def refresh_sanctions(request: Request, db: Session = Depends(get_db)):
    if get_settings().demo_mode:
        return _home(request, db, "Demo mode uses the invented sample list only.", 400)
    try:
        uksl.refresh(db)
    except Exception as e:  # network or format problem: show it, keep the old snapshot
        db.rollback()
        return _home(request, db, f"Could not refresh the UK Sanctions List: {e}", 502)
    return RedirectResponse("/", status_code=303)


@protected.get("/activity", response_class=HTMLResponse)
def activity(request: Request, page: int = 1, db: Session = Depends(get_db)):
    total = db.scalar(select(func.count()).select_from(AuditEntry))
    page = Paged.clamp(page, ACTIVITY_PAGE_SIZE, total)
    entries = db.scalars(
        select(AuditEntry)
        .order_by(AuditEntry.id.desc())
        .offset((page - 1) * ACTIVITY_PAGE_SIZE)
        .limit(ACTIVITY_PAGE_SIZE)
    ).all()
    paged = Paged(list(entries), page, ACTIVITY_PAGE_SIZE, request, "page", total=total)
    return templates.TemplateResponse(request, "activity.html", {"entries": paged})


@protected.get("/demo", response_class=HTMLResponse)
def demo_walkthrough(request: Request):
    if not get_settings().demo_mode:
        raise HTTPException(404, "Demo mode is off")
    from app.demo import SAMPLE_CLIENTS

    return templates.TemplateResponse(request, "demo.html", {"clients": SAMPLE_CLIENTS})


app.include_router(public)
app.include_router(protected)
