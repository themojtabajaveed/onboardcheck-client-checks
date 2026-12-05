"""Risk flags: a plain rule list. Score = sum of the weights of the rules that fire.

Every rule reads only stored evidence (Companies House responses as fetched, and
the sanctions screening) and reports the source URL and fetch time it relied on.
Dates are judged "as at" the profile fetch time, so a pack re-rendered later
gives the same answer. The score is a prompt for review, not a verdict.
"""

from dataclasses import dataclass
from datetime import date, datetime, timedelta

from app.config import UKSL_PAGE_URL
from app.lookup import CORPORATE_PSC_KINDS
from app.models import Check, Screening, SourceRecord

RECENT_DAYS = 365  # "recent" / "under 12 months"
RESIGNATIONS_THRESHOLD = 3  # resignations in RECENT_DAYS that make an officer worth a look

ADVERSE_STATUSES = {
    "dissolved", "liquidation", "receivership", "administration", "voluntary-arrangement",
    "insolvency-proceedings", "converted-closed", "removed", "closed",
}  # fmt: skip
UK_COUNTRIES = {
    "united kingdom", "uk", "england", "wales", "scotland", "northern ireland",
    "great britain", "england and wales", "england & wales", "gb",
}  # fmt: skip
NO_PSC_MARKERS = (
    "no-individual-or-entity",
    "not-identified",
    "not-yet-completed",
    "not-confirmed",
    "no-response",
    "restrictions-notice",
    "failed-to-confirm",
)


@dataclass(frozen=True)
class Rule:
    code: str
    title: str
    weight: int
    description: str


RULES = [
    Rule("sanctions_candidate", "Sanctions candidate hit", 50,
         "At least one name scored at or above the threshold against the UK Sanctions List "
         "and has not been marked a false match by a reviewer."),
    Rule("company_status", "Company dissolved, in insolvency or dormant", 25,
         "Companies House status is dissolved, liquidation, administration, receivership, "
         "voluntary arrangement, insolvency proceedings, removed or closed; or the last "
         "accounts filed were dormant accounts."),
    Rule("strike_off", "Proposal to strike off", 20,
         "Companies House's company status detail says there is an active proposal to strike "
         "the company off the register ('active-proposal-to-strike-off')."),
    Rule("recently_incorporated", "Incorporated under 12 months ago", 10,
         "Date of creation is less than 365 days before the profile was fetched."),
    Rule("no_psc", "No PSC listed, or PSC statement says none identified", 20,
         "No current person with significant control is registered, or a current PSC "
         "statement says none was identified or the details are not confirmed. Exception: "
         "a plc with no current PSC and no PSC statement may be a listed company, which is "
         "exempt; that case is shown as a Check for the reviewer and scores 0 points."),
    Rule("overseas_or_corporate_psc", "Overseas or corporate PSC", 15,
         "A current PSC is a corporate entity or legal person, or an individual whose "
         "country of residence is outside the UK."),
    Rule("officer_resignations", "Officer with many recent resignations", 15,
         f"A current officer resigned from {RESIGNATIONS_THRESHOLD} or more appointments "
         f"(at any company) in the {RECENT_DAYS} days before the fetch."),
    Rule("registered_office_changed", "Registered office changed recently", 10,
         f"A change of registered office address (form AD01) was filed in the last "
         f"{RECENT_DAYS} days."),
    Rule("overdue_filings", "Overdue accounts or confirmation statement", 20,
         "Companies House marks the accounts or the confirmation statement as overdue."),
]  # fmt: skip
RULES_BY_CODE = {r.code: r for r in RULES}


@dataclass
class Flag:
    rule: Rule
    fired: bool
    assessed: bool
    reason: str
    source_url: str | None
    api_url: str | None
    fetched_at: datetime | None
    # A "Check" is shown to the reviewer but scores 0 points. Only the no-PSC rule uses it.
    check: bool = False

    @property
    def points(self) -> int:
        return self.rule.weight if self.fired else 0


def _d(value: str | None) -> date | None:
    try:
        return date.fromisoformat(value) if value else None
    except ValueError:
        return None


def _flag(code, fired, reason, rec: SourceRecord | None, assessed=True) -> Flag:
    return Flag(
        RULES_BY_CODE[code],
        fired,
        assessed,
        reason,
        rec.public_url if rec else None,
        rec.api_url if rec else None,
        rec.fetched_at if rec else None,
    )


def evaluate(check: Check, screening: Screening | None) -> list[Flag]:
    by_kind: dict[str, list[SourceRecord]] = {}
    for rec in check.sources:
        by_kind.setdefault(rec.kind, []).append(rec)
    profile_rec = by_kind["profile"][0]
    profile = profile_rec.raw_json or {}
    as_at = profile_rec.fetched_at.date()
    recent_from = as_at - timedelta(days=RECENT_DAYS)
    flags = []

    # 1. Sanctions
    if screening is None:
        flags.append(
            Flag(
                RULES_BY_CODE["sanctions_candidate"],
                False,
                False,
                "Not screened: no UK Sanctions List snapshot loaded.",
                UKSL_PAGE_URL,
                None,
                None,
            )
        )
    else:
        open_hits = [h for h in screening.hits if h.status != "false_match"]
        snap = screening.sanctions_list
        list_date = snap.list_date.strftime("%d %b %Y") if snap.list_date else snap.list_date_raw
        if open_hits:
            confirmed = sum(1 for h in open_hits if h.status == "confirmed_match")
            reason = (
                f"{len(open_hits)} candidate hit(s) not marked false match "
                f"({confirmed} confirmed by reviewer). Sanctions list date {list_date}."
            )
        else:
            reason = (
                f"No open candidate hits at threshold {screening.threshold:g}. "
                f"Sanctions list date {list_date}."
            )
        flags.append(
            Flag(
                RULES_BY_CODE["sanctions_candidate"],
                bool(open_hits),
                True,
                reason,
                snap.source_url,
                None,
                snap.downloaded_at,
            )
        )

    # 2. Status / dormant
    status = profile.get("company_status", "")
    last_accounts_type = ((profile.get("accounts") or {}).get("last_accounts") or {}).get("type")
    if status in ADVERSE_STATUSES:
        flags.append(_flag("company_status", True, f"Company status is '{status}'.", profile_rec))
    elif last_accounts_type == "dormant":
        flags.append(
            _flag("company_status", True, "Last accounts filed were dormant accounts.", profile_rec)
        )
    else:
        flags.append(
            _flag(
                "company_status",
                False,
                f"Company status is '{status or 'not given'}'; last accounts type "
                f"'{last_accounts_type or 'not given'}'.",
                profile_rec,
            )
        )

    # 2b. Proposal to strike off: read only from company_status_detail, a field the profile
    # already carries. Its published values (Companies House api-enumerations, constants.yml)
    # include 'active-proposal-to-strike-off'; no other strike-off value is listed there.
    detail = (profile.get("company_status_detail") or "").strip().lower()
    if "proposal-to-strike-off" in detail:
        flags.append(
            _flag(
                "strike_off",
                True,
                f"Company status detail is '{detail}': an active proposal to strike "
                "the company off the register.",
                profile_rec,
            )
        )
    elif detail:
        flags.append(
            _flag(
                "strike_off",
                False,
                f"Company status detail is '{detail}', not a proposal to strike off.",
                profile_rec,
            )
        )
    else:
        flags.append(
            _flag(
                "strike_off",
                False,
                "Companies House gives no company status detail, so no proposal to "
                "strike off is shown. Gazette notices in the filing history are not "
                "read.",
                profile_rec,
            )
        )

    # 3. Age
    created = _d(profile.get("date_of_creation"))
    if created is None:
        flags.append(
            _flag(
                "recently_incorporated",
                False,
                "No date of creation given.",
                profile_rec,
                assessed=False,
            )
        )
    else:
        young = created > recent_from
        flags.append(
            _flag(
                "recently_incorporated",
                young,
                f"Incorporated {created.strftime('%d %b %Y')} "
                f"({(as_at - created).days} days before fetch).",
                profile_rec,
            )
        )

    # 4 and 5. PSCs
    psc_recs = by_kind.get("pscs", [])
    pscs = [i for r in psc_recs for i in (r.raw_json or {}).get("items") or []]
    active = [p for p in pscs if not p.get("ceased_on")]
    stmt_rec = (by_kind.get("psc_statements") or [None])[0]
    stmts = (
        [s for s in ((stmt_rec.raw_json or {}).get("items") or []) if not s.get("ceased_on")]
        if stmt_rec
        else []
    )
    no_psc_stmts = [
        s.get("statement", "")
        for s in stmts
        if any(m in s.get("statement", "") for m in NO_PSC_MARKERS)
    ]
    psc_rec = psc_recs[0] if psc_recs else None
    exemption_note = (
        "Note: companies traded on a UK or EEA regulated market are exempt from "
        "keeping a PSC register; the reviewer should consider this."
    )
    if not active and not stmts and profile.get("type") == "plc":
        # Possibly a listed company, which is exempt. Companies House has no "listed"
        # field, so this is shown as a Check for the reviewer and scores 0 points.
        flags.append(
            Flag(
                RULES_BY_CODE["no_psc"], False, True,
                "Check, not scored: public limited company (plc) with no current PSC and no "
                f"PSC statement. {exemption_note} Listing status is not confirmed from "
                "Companies House: the reviewer should confirm whether the company's shares "
                "are traded on a UK or EEA regulated market. If they are not, treat this "
                "as the 20-point flag.",
                psc_rec.public_url if psc_rec else None,
                psc_rec.api_url if psc_rec else None,
                psc_rec.fetched_at if psc_rec else None,
                check=True,
            )
        )  # fmt: skip
    elif not active or no_psc_stmts:
        parts = []
        if not active:
            parts.append("No current PSC is registered.")
        if no_psc_stmts:
            parts.append("Current PSC statement(s): " + ", ".join(no_psc_stmts) + ".")
        parts.append(exemption_note)
        flags.append(
            _flag(
                "no_psc", True, " ".join(parts), stmt_rec if no_psc_stmts and stmt_rec else psc_rec
            )
        )
    else:
        flags.append(_flag("no_psc", False, f"{len(active)} current PSC(s) registered.", psc_rec))

    concerns = []
    for p in active:
        kind = p.get("kind", "")
        if kind in CORPORATE_PSC_KINDS:
            country = (p.get("identification") or {}).get("country_registered") or "not given"
            concerns.append(
                f"{p.get('name')} is a corporate/legal-person PSC (registered in {country})"
            )
            continue
        residence = p.get("country_of_residence") or (p.get("address") or {}).get("country")
        if residence and residence.strip().lower() not in UK_COUNTRIES:
            concerns.append(f"{p.get('name')} resides in {residence}")
    flags.append(
        _flag(
            "overseas_or_corporate_psc",
            bool(concerns),
            "; ".join(concerns) + "."
            if concerns
            else "No current corporate or overseas-resident PSC.",
            psc_rec,
        )
    )

    # 6. Officer resignations
    appt_recs = {r.id: r for r in by_kind.get("officer_appointments", [])}
    current = [p for p in check.parties if p.role == "officer" and p.is_current]
    busiest = None
    histories = 0
    for party in current:
        extra = party.extra or {}
        # appointments_source_id: checks stored before every page was fetched
        ids = extra.get("appointments_source_ids") or [extra.get("appointments_source_id")]
        recs = [appt_recs[i] for i in ids if i in appt_recs]
        if not recs:
            continue
        histories += 1
        items = [a for r in recs for a in (r.raw_json or {}).get("items") or []]
        n = sum(1 for a in items if (_d(a.get("resigned_on")) or date.min) > recent_from)
        if busiest is None or n > busiest[1]:
            busiest = (party, n, recs[0])
    if busiest is None:
        flags.append(
            _flag(
                "officer_resignations",
                False,
                "Officer appointment histories were not fetched.",
                None,
                assessed=False,
            )
        )
    else:
        party, n, rec = busiest
        flags.append(
            _flag(
                "officer_resignations",
                n >= RESIGNATIONS_THRESHOLD,
                f"Highest: {party.name} with {n} resignation(s) in the last "
                f"{RECENT_DAYS} days (histories checked for {histories} of {len(current)} "
                "current officers).",
                rec,
            )
        )

    # 7. Registered office change
    fh_rec = (by_kind.get("filing_history_address") or [None])[0]
    if fh_rec is None or fh_rec.raw_json is None:
        flags.append(
            _flag(
                "registered_office_changed",
                False,
                "Filing history not available.",
                fh_rec,
                assessed=False,
            )
        )
    else:
        changes = sorted(
            (
                d
                for f in fh_rec.raw_json.get("items") or []
                if f.get("type") == "AD01" and (d := _d(f.get("date"))) and d > recent_from
            ),
            reverse=True,
        )
        flags.append(
            _flag(
                "registered_office_changed",
                bool(changes),
                f"{len(changes)} AD01 filing(s) in the last {RECENT_DAYS} days"
                + (f", latest {changes[0].strftime('%d %b %Y')}." if changes else "."),
                fh_rec,
            )
        )

    # 8. Overdue
    accounts_overdue = bool((profile.get("accounts") or {}).get("overdue"))
    cs_overdue = bool((profile.get("confirmation_statement") or {}).get("overdue"))
    overdue = [
        w for w, o in (("accounts", accounts_overdue), ("confirmation statement", cs_overdue)) if o
    ]
    flags.append(
        _flag(
            "overdue_filings",
            bool(overdue),
            ("Overdue: " + " and ".join(overdue) + ".")
            if overdue
            else "Accounts and confirmation statement are not marked overdue.",
            profile_rec,
        )
    )
    return flags


def checks(flags: list[Flag]) -> list[Flag]:
    return [f for f in flags if f.check]


def total(flags: list[Flag]) -> int:
    return sum(f.points for f in flags)
