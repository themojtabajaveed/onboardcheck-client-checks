"""Fetch a company from Companies House and store every response as evidence."""

import re

from sqlalchemy.orm import Session

from app.ch_client import (
    CompaniesHouseClient,
    CompaniesHouseError,
    Fetched,
    normalise_company_number,
)
from app.config import CH_WEB_URL, get_settings
from app.models import AuditEntry, Check, Party, SourceRecord

# Every page is fetched until Companies House's reported total is reached. This ceiling
# only stops a runaway loop if the API keeps reporting more than it returns; if it is ever
# reached, the shortfall is shown on the review screen and in the pack (see completeness).
MAX_PAGES = 200  # 100 items a page: 20,000 officers or PSCs
MAX_APPOINTMENT_PAGES = 40  # 50 a page: 2,000 appointments for one officer


def web_base() -> str:
    """Companies House website, or the invented sample domain in demo mode."""
    if get_settings().demo_mode:
        from app.demo import SAMPLE_WEB_BASE

        return SAMPLE_WEB_BASE
    return CH_WEB_URL


def public_url(kind: str, number: str) -> str:
    """The human-readable Companies House page for a record, for the evidence pack."""
    base = f"{web_base()}/company/{number}"
    return {
        "profile": base,
        "officers": f"{base}/officers",
        "pscs": f"{base}/persons-with-significant-control",
        "psc_statements": f"{base}/persons-with-significant-control",
        "filing_history_address": f"{base}/filing-history?category=address",
    }.get(kind, base)


def _store(db: Session, check: Check, kind: str, fetched: Fetched, pub: str | None) -> SourceRecord:
    rec = SourceRecord(
        check=check,
        kind=kind,
        api_url=fetched.api_url,
        public_url=pub,
        http_status=fetched.http_status,
        fetched_at=fetched.fetched_at,
        raw_json=fetched.data,
    )
    db.add(rec)
    db.flush()
    return rec


def reported_total(data: dict | None) -> int | None:
    """The number of items Companies House says the list holds."""
    if not data:
        return None
    if data.get("total_results") is not None:
        return int(data["total_results"])
    counts = [data.get(k) for k in ("active_count", "ceased_count", "resigned_count")]
    known = [int(c) for c in counts if c is not None]
    return sum(known) if known else None


def _paged(fetch, key: str, size: int, max_pages: int = MAX_PAGES) -> list[Fetched]:
    """Fetch every page of a list, `size` items at a time.

    Stops on an empty or missing page, or once the reported total is reached on a short
    page. A full page that lands exactly on the reported total gets one more request, so
    a total that Companies House under-reports cannot cut the list short. With no total
    given, it pages until a short page. If the API repeats a page (ignoring start_index),
    it stops rather than store duplicates. max_pages is only a guard against a runaway
    loop; any shortfall is reported by evidence.completeness."""
    pages: list[Fetched] = []
    start = 0
    previous = None
    for _ in range(max_pages):
        page = fetch(key, start_index=start, items_per_page=size)
        if page.data is None:
            pages.append(page)
            break
        items = page.data.get("items") or []
        echoed = page.data.get("start_index")
        repeated = items and (items == previous or (echoed is not None and int(echoed) != start))
        if pages and repeated:
            break
        pages.append(page)
        if not items:
            break
        previous = items
        start += len(items)
        total = reported_total(page.data)
        if len(items) < size and (total is None or start >= total):
            break
    return pages


def run_lookup(db: Session, client: CompaniesHouseClient, raw_number: str, actor: str) -> Check:
    number = normalise_company_number(raw_number)
    # The number becomes part of every request path: a stray "?" or "#" would turn the
    # officer and PSC requests into profile requests and screen nobody.
    if not re.fullmatch(r"[A-Z0-9]{8}", number):
        raise CompaniesHouseError(
            f"'{raw_number.strip()}' is not a company number: expected 8 letters or digits."
        )
    profile = client.company_profile(number)
    if profile.data is None:
        raise CompaniesHouseError(f"No company found with number {number}")

    check = Check(company_number=number, company_name=profile.data.get("company_name"))
    db.add(check)
    db.flush()
    _store(db, check, "profile", profile, public_url("profile", number))

    for page in _paged(client.officers, number, 100):
        _store(db, check, "officers", page, public_url("officers", number))
    for page in _paged(client.pscs, number, 100):
        _store(db, check, "pscs", page, public_url("pscs", number))
    _store(
        db,
        check,
        "psc_statements",
        client.psc_statements(number),
        public_url("psc_statements", number),
    )
    _store(
        db,
        check,
        "filing_history_address",
        client.filing_history(number, "address"),
        public_url("filing_history_address", number),
    )

    build_parties(db, check)

    # Every current officer's other appointments, every page of them.
    for party in check.parties:
        if party.role != "officer" or not party.is_current:
            continue
        path = (party.extra or {}).get("appointments_path")
        if not path:
            continue
        ids = [
            _store(db, check, "officer_appointments", page, web_base() + path).id
            for page in _paged(client.officer_appointments, path, 50, MAX_APPOINTMENT_PAGES)
        ]
        party.extra = {**(party.extra or {}), "appointments_source_ids": ids}

    db.add(
        AuditEntry(
            check=check,
            actor=actor,
            action="lookup",
            note=f"Fetched Companies House records for {number}",
        )
    )
    db.commit()
    return check


CORPORATE_PSC_KINDS = {
    "corporate-entity-person-with-significant-control",
    "legal-person-person-with-significant-control",
    "corporate-entity-beneficial-owner",
    "legal-person-beneficial-owner",
}


def build_parties(db: Session, check: Check) -> None:
    """Turn stored raw responses into the list of names to screen."""
    for rec in list(check.sources):
        data = rec.raw_json or {}
        if rec.kind == "profile":
            db.add(
                Party(
                    check=check,
                    source=rec,
                    role="company",
                    is_individual=False,
                    name=data.get("company_name", ""),
                    detail=data.get("type"),
                    is_current=True,
                )
            )
        elif rec.kind == "officers":
            for item in data.get("items") or []:
                if not item.get("name"):
                    continue
                role = item.get("officer_role", "")
                dob = item.get("date_of_birth") or {}
                db.add(
                    Party(
                        check=check,
                        source=rec,
                        role="officer",
                        is_individual=not role.startswith("corporate")
                        and not item.get("identification"),
                        name=item["name"],
                        detail=role,
                        is_current=not item.get("resigned_on"),
                        dob_year=dob.get("year"),
                        nationality=item.get("nationality"),
                        extra={
                            "appointed_on": item.get("appointed_on"),
                            "resigned_on": item.get("resigned_on"),
                            "dob_month": dob.get("month"),
                            "country_of_residence": item.get("country_of_residence"),
                            "appointments_path": (
                                (item.get("links") or {}).get("officer") or {}
                            ).get("appointments"),
                        },
                    )
                )
        elif rec.kind == "pscs":
            for item in data.get("items") or []:
                kind = item.get("kind", "")
                if not item.get("name"):
                    continue  # super-secure PSCs carry no name; noted on the review screen
                dob = item.get("date_of_birth") or {}
                ident = item.get("identification") or {}
                address = item.get("address") or {}
                db.add(
                    Party(
                        check=check,
                        source=rec,
                        role="psc",
                        is_individual=kind not in CORPORATE_PSC_KINDS,
                        name=item["name"],
                        detail=kind,
                        is_current=not item.get("ceased_on"),
                        dob_year=dob.get("year"),
                        nationality=item.get("nationality"),
                        extra={
                            "notified_on": item.get("notified_on"),
                            "ceased_on": item.get("ceased_on"),
                            "natures_of_control": item.get("natures_of_control") or [],
                            "country_of_residence": item.get("country_of_residence"),
                            "address_country": address.get("country"),
                            "country_registered": ident.get("country_registered"),
                            "legal_authority": ident.get("legal_authority"),
                            "legal_form": ident.get("legal_form"),
                        },
                    )
                )
    db.flush()
    db.refresh(check)
