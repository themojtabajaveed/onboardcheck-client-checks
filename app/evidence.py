"""Assemble everything the review screen and the printable pack show."""

from datetime import UTC, datetime

from sqlalchemy.orm import Session

from app import risk
from app.ch_client import CompaniesHouseClient
from app.config import UKSL_FORMAT_GUIDE_URL, UKSL_PAGE_URL, get_settings
from app.lookup import reported_total, run_lookup
from app.models import Check
from app.sanctions import screen, uksl

FOOTER = "Client onboarding checks. Reviewer decision required. Not legal advice."
# Reviewer decisions on a fired flag or a Check. They are recorded with a reason and
# shown in the pack; they never change the score.
# The sanctions rule is decided hit by hit on the candidate cards, never as a flag.
PER_HIT_RULES = {"sanctions_candidate"}


def needs_flag_review(flag) -> bool:
    return (flag.fired or flag.check) and flag.rule.code not in PER_HIT_RULES


FLAG_DECISIONS = {
    "proceed": "Reviewed: proceed, reason recorded",
    "escalate": "Escalate to MLRO",
}


def create_check(db: Session, client: CompaniesHouseClient, number: str, actor: str) -> Check:
    """Lookup, then screen against the latest cached list (if one is loaded)."""
    check = run_lookup(db, client, number, actor)
    snapshot = uksl.current_list(db)
    if snapshot is not None:
        screen.run_screening(db, check, snapshot, get_settings().match_threshold, actor)
    return check


def latest_screening(check: Check):
    return check.screenings[-1] if check.screenings else None


def completeness(check: Check) -> list[dict]:
    """For each list fetched page by page: how many items Companies House reported and how
    many were fetched. A shortfall is shown on the review screen and in the pack."""
    by_kind: dict[str, list] = {}
    for rec in check.sources:
        by_kind.setdefault(rec.kind, []).append(rec)
    rows = []
    for kind, label in (("officers", "Officers"), ("pscs", "Persons with significant control")):
        recs = by_kind.get(kind) or []
        if not recs or recs[0].raw_json is None:
            continue
        fetched = sum(len((r.raw_json or {}).get("items") or []) for r in recs)
        reported = reported_total(recs[0].raw_json)
        rows.append(
            {
                "label": label,
                "fetched": fetched,
                "reported": reported,
                "complete": reported is None or fetched >= reported,
            }
        )
    appt = by_kind.get("officer_appointments") or []
    if appt:
        short = 0
        officers = 0
        for party in check.parties:
            extra = party.extra or {}
            # appointments_source_id: one page per officer, stored before milestone 3
            ids = set(extra.get("appointments_source_ids") or [extra.get("appointments_source_id")])
            recs = [r for r in appt if r.id in ids]
            if not recs:
                continue
            officers += 1
            got = sum(len((r.raw_json or {}).get("items") or []) for r in recs)
            want = reported_total(recs[0].raw_json)
            if want is not None and got < want:
                short += 1
        rows.append(
            {
                "label": "Current officers' appointment histories",
                "fetched": officers - short,
                "reported": officers,
                "complete": short == 0,
            }
        )
    return rows


def build_context(check: Check) -> dict:
    by_kind: dict[str, list] = {}
    for rec in check.sources:
        by_kind.setdefault(rec.kind, []).append(rec)
    profile_rec = by_kind["profile"][0]
    screening = latest_screening(check)
    flags = risk.evaluate(check, screening)

    hits_by_party: dict[int, list] = {}
    if screening:
        for h in sorted(screening.hits, key=lambda h: -h.score):
            hits_by_party.setdefault(h.party_id, []).append(h)

    latest_review = {}
    for r in check.flag_reviews:
        latest_review[r.rule_code] = r  # ordered by id, so the last one wins
    flags_awaiting = [f for f in flags if needs_flag_review(f) and f.rule.code not in latest_review]

    psc_items = [i for r in by_kind.get("pscs", []) for i in (r.raw_json or {}).get("items") or []]
    stmt_rec = (by_kind.get("psc_statements") or [None])[0]
    return {
        "check": check,
        "profile": profile_rec.raw_json or {},
        "profile_rec": profile_rec,
        "company_party": next((p for p in check.parties if p.role == "company"), None),
        "officers": sorted(
            (p for p in check.parties if p.role == "officer"),
            key=lambda p: (not p.is_current, p.name),
        ),
        "pscs": sorted(
            (p for p in check.parties if p.role == "psc"), key=lambda p: (not p.is_current, p.name)
        ),
        "super_secure_count": sum(1 for i in psc_items if not i.get("name")),
        "nameless_officers_count": sum(
            1
            for r in by_kind.get("officers", [])
            for i in (r.raw_json or {}).get("items") or []
            if not i.get("name")
        ),
        "psc_statements": [s for s in ((stmt_rec.raw_json or {}).get("items") or [])]
        if stmt_rec
        else [],
        "psc_statements_rec": stmt_rec,
        "officers_rec": (by_kind.get("officers") or [None])[0],
        "pscs_rec": (by_kind.get("pscs") or [None])[0],
        "screening": screening,
        "snapshot": screening.sanctions_list if screening else None,
        "hits_by_party": hits_by_party,
        "hit_count": len(screening.hits) if screening else 0,
        "pending_count": sum(1 for h in screening.hits if h.status == "pending")
        if screening
        else 0,
        "flags": flags,
        "completeness": completeness(check),
        "flag_reviews": latest_review,
        "flags_awaiting": flags_awaiting,
        "flag_decisions": FLAG_DECISIONS,
        "reviewable_flags": [f for f in flags if needs_flag_review(f)],
        "score": risk.total(flags),
        "sources": check.sources,
        "audit": check.audit,
        "generated_at": datetime.now(UTC),
        "footer": FOOTER,
        "uksl_page_url": UKSL_PAGE_URL,
        "uksl_format_url": UKSL_FORMAT_GUIDE_URL,
        "decisions": screen.DECISIONS,
    }
