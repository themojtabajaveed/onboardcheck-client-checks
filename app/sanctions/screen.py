"""Screen every party of a check against a cached UK Sanctions List snapshot.

Hits are candidates only. Nothing here clears or confirms a hit: every hit is
created with status "pending" and waits for a reviewer.
"""

import re
from dataclasses import dataclass

from rapidfuzz import fuzz, process
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import (
    AuditEntry,
    Check,
    Hit,
    SanctionsEntry,
    SanctionsList,
    SanctionsName,
    Screening,
    utcnow,
)
from app.sanctions.matching import prefilter_cutoff, score
from app.sanctions.normalise import fold, normalise

# Companies House gives demonyms ("British"); the list may give countries ("United Kingdom").
# Irregular demonyms, and pairs a stem rule would get wrong, are listed explicitly.
_NATIONALITY_ALIASES = {
    "british": "united kingdom", "english": "united kingdom", "scottish": "united kingdom",
    "welsh": "united kingdom", "northern irish": "united kingdom", "uk": "united kingdom",
    "great britain": "united kingdom", "american": "united states", "usa": "united states",
    "united states of america": "united states", "dutch": "netherlands",
    "swiss": "switzerland", "emirati": "united arab emirates", "french": "france",
    "irish": "ireland", "danish": "denmark", "swedish": "sweden", "finnish": "finland",
    "polish": "poland", "spanish": "spain", "greek": "greece", "thai": "thailand",
    "filipino": "philippines", "burmese": "myanmar", "lebanese": "lebanon",
    "congolese": "congo", "moroccan": "morocco", "peruvian": "peru", "slovak": "slovakia",
    "bosnian": "bosnia and herzegovina", "afghan": "afghanistan", "kazakh": "kazakhstan",
    "uzbek": "uzbekistan", "tajik": "tajikistan", "kyrgyz": "kyrgyzstan",
    "turkmen": "turkmenistan", "saudi": "saudi arabia", "turkish": "turkey",
    "nigerian": "nigeria", "nigerien": "niger",
}  # fmt: skip
_DEMONYM_SUFFIXES = {"", "n", "an", "ian", "ean", "ese", "i"}


@dataclass
class _Index:
    """Normalised names of one list snapshot, split by individual / non-individual."""

    individual: list[tuple[str, int, int]]  # (normalised, name_id, entry_id)
    other: list[tuple[str, int, int]]


_cache: dict[int, _Index] = {}


def _index(db: Session, list_id: int) -> _Index:
    if list_id in _cache:
        return _cache[list_id]
    rows = db.execute(
        select(
            SanctionsName.id, SanctionsName.name, SanctionsEntry.id, SanctionsEntry.designation_type
        )
        .join(SanctionsEntry, SanctionsName.entry_id == SanctionsEntry.id)
        .where(SanctionsName.list_id == list_id, SanctionsName.is_non_latin.is_(False))
    ).all()
    idx = _Index([], [])
    for name_id, name, entry_id, dtype in rows:
        individual = (dtype or "").strip().lower() == "individual"
        norm = normalise(name, is_individual=individual)
        if norm:
            (idx.individual if individual else idx.other).append((norm, name_id, entry_id))
    _cache[list_id] = idx
    return idx


def dob_signal(party_year: int | None, entry_years: list[int] | None) -> str:
    if not party_year or not entry_years:
        return "unknown"
    return "match" if party_year in entry_years else "mismatch"


def _nat_key(value: str) -> str:
    v = re.sub(r"\(.*?\)", "", fold(value)).strip()  # "Congo (Democratic Republic)" -> "congo"
    return _NATIONALITY_ALIASES.get(v, v)


def _same_nationality(a: str, b: str) -> bool:
    """'russian' ~ 'russia', 'guinean' ~ 'guinea'. Not 'austrian' ~ 'australia': the
    country (minus a final a/e/y) must be a whole prefix, followed by a demonym ending."""
    if a == b:
        return True
    for country, demonym in ((a, b), (b, a)):
        stem = country.rstrip("aey")
        if len(stem) >= 3 and demonym.startswith(stem):
            if demonym[len(stem) :] in _DEMONYM_SUFFIXES:
                return True
    return False


def nationality_signal(party_nat: str | None, entry_nats: list[str] | None) -> str:
    if not party_nat or not entry_nats:
        return "unknown"
    party_keys = {_nat_key(p) for p in party_nat.replace("/", ",").split(",") if p.strip()}
    for nat in entry_nats:
        k = _nat_key(nat)
        if any(_same_nationality(k, p) for p in party_keys):
            return "match"
    return "mismatch"


def candidates(db: Session, list_id: int, name: str, is_individual: bool, threshold: float):
    """Yield (name_id, entry_id, NameScore) for list names scoring >= threshold."""
    query = normalise(name, is_individual)
    if not query:
        return
    idx = _index(db, list_id)
    pool = idx.individual if is_individual else idx.other
    choices = [n for n, _, _ in pool]
    best: dict[int, tuple[int, object]] = {}  # entry_id -> (name_id, score), keep best per entry
    for _choice, _prefilter_score, i in process.extract(
        query,
        choices,
        scorer=fuzz.token_set_ratio,
        score_cutoff=prefilter_cutoff(threshold),
        limit=None,
    ):
        s = score(query, choices[i])
        if s.combined < threshold:
            continue
        _, name_id, entry_id = pool[i]
        if entry_id not in best or s.combined > best[entry_id][1].combined:
            best[entry_id] = (name_id, s)
    for entry_id, (name_id, s) in best.items():
        yield name_id, entry_id, s


def entry_fingerprint(entry: SanctionsEntry) -> tuple:
    """What a reviewer compared when deciding. If any of it changes between list
    snapshots, an earlier decision about this entry is not carried over."""
    return (
        (entry.designation_type or "").strip().lower(),
        (entry.regime_name or "").strip(),
        tuple(sorted(entry.dobs_raw or [])),
        tuple(sorted(entry.nationalities or [])),
        (entry.last_updated or "").strip(),
        # name type and alias strength too: a good alias downgraded to a weak one is a change
        tuple(sorted((n.name, n.name_type or "", n.alias_strength or "") for n in entry.names)),
    )


def _previous_decisions(check: Check, before: Screening) -> dict[tuple, Hit]:
    """Decided hits of the latest earlier screening, keyed by (party, list Unique ID)."""
    earlier = [s for s in check.screenings if s.id != before.id]
    if not earlier:
        return {}
    return {(h.party_id, h.entry.unique_id): h for h in earlier[-1].hits if h.status in DECISIONS}


def run_screening(
    db: Session, check: Check, snapshot: SanctionsList, threshold: float, actor: str
) -> Screening:
    screening = Screening(check=check, list_id=snapshot.id, threshold=threshold)
    db.add(screening)
    db.flush()
    previous = _previous_decisions(check, screening)
    screened = 0
    carried: list[Hit] = []
    not_carried: list[Hit] = []
    for party in check.parties:
        if not party.name.strip():
            continue
        screened += 1
        for name_id, entry_id, s in candidates(
            db, snapshot.id, party.name, party.is_individual, threshold
        ):
            name = db.get(SanctionsName, name_id)
            entry = db.get(SanctionsEntry, entry_id)
            hit = Hit(
                screening=screening,
                party_id=party.id,
                entry_id=entry_id,
                matched_name=name.name,
                matched_name_type=name.name_type,
                matched_alias_strength=name.alias_strength,
                score=s.combined,
                token_set_score=s.token_set,
                jaro_winkler_score=s.jaro_winkler,
                dob_signal=dob_signal(party.dob_year, entry.dob_years)
                if party.is_individual
                else "n/a",
                nationality_signal=nationality_signal(party.nationality, entry.nationalities)
                if party.is_individual
                else "n/a",
                status="pending",
            )
            old = previous.get((party.id, entry.unique_id))
            if old is not None:
                if old.matched_name != name.name:
                    hit.carry_note = (
                        f"Not carried over: earlier decision ({DECISIONS[old.status]}) was about "
                        f"the list name '{old.matched_name}'; this match is on '{name.name}'."
                    )
                    not_carried.append(hit)
                elif entry_fingerprint(old.entry) != entry_fingerprint(entry):
                    hit.carry_note = (
                        f"Not carried over: the list entry {entry.unique_id} changed since the "
                        f"earlier decision ({DECISIONS[old.status]}) was made."
                    )
                    not_carried.append(hit)
                else:
                    hit.status = old.status
                    hit.reviewer = old.reviewer
                    hit.decision_note = old.decision_note
                    hit.decided_at = old.decided_at
                    hit.carried_from_hit_id = old.id
                    hit.carry_note = (
                        f"Carried over from screening #{old.screening_id}: "
                        f"{DECISIONS[old.status]} by {old.reviewer} on "
                        f"{old.decided_at:%d %b %Y}. Same name, same list entry, unchanged."
                    )
                    carried.append(hit)
            db.add(hit)
    screening.parties_screened = screened
    db.flush()
    for hit in carried + not_carried:
        db.add(
            AuditEntry(
                check=check,
                hit_id=hit.id,
                actor=actor,
                action="decision_carried_over" if hit in carried else "decision_not_carried_over",
                note=hit.carry_note,
            )
        )
    pending = sum(1 for h in screening.hits if h.status == "pending")
    db.add(
        AuditEntry(
            check=check,
            actor=actor,
            action="screen",
            note=(
                f"Screened {screened} names against sanctions list snapshot {snapshot.id} "
                f"(list date {_list_date(snapshot)}) at threshold "
                f"{threshold:g}; {len(screening.hits)} candidate hit(s): "
                f"{len(carried)} earlier decision(s) carried over, {pending} awaiting review"
            ),
        )
    )
    db.commit()
    return screening


def _list_date(snapshot: SanctionsList) -> str:
    if snapshot.list_date:
        return snapshot.list_date.strftime("%d %b %Y")
    return snapshot.list_date_raw or "not stated"


DECISIONS = {"confirmed_match": "Confirmed match", "false_match": "False match"}


def record_decision(db: Session, hit: Hit, decision: str, reviewer: str, note: str) -> None:
    if decision not in DECISIONS:
        raise ValueError("decision must be confirmed_match or false_match")
    if not reviewer.strip() or not note.strip():
        raise ValueError("reviewer name and a note are both required")
    hit.status = decision
    hit.reviewer = reviewer.strip()
    hit.decision_note = note.strip()
    hit.decided_at = utcnow()
    db.add(
        AuditEntry(
            check=hit.screening.check,
            hit_id=hit.id,
            actor=hit.reviewer,
            action=f"decision:{decision}",
            note=hit.decision_note,
            at=hit.decided_at,
        )
    )
    db.commit()
