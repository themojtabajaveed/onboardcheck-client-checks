"""UK Sanctions List (FCDO) download, parse and local cache.

Column names follow the FCDO format guide for the CSV
(https://www.gov.uk/guidance/format-guide-for-the-uk-sanctions-list). The CSV has
one metadata line before the header row, then one row per name *and* address of
a designation, so a designation's names repeat and are de-duplicated here.
We read columns by header name, never by position.
"""

import csv
import hashlib
import io
import re
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import UKSL_CSV_URL, UKSL_PAGE_URL
from app.models import SanctionsEntry, SanctionsList, SanctionsName
from app.sanctions.normalise import is_latin

REQUIRED_COLUMNS = [
    "Unique ID",
    "Designation Type",
    "Name 1",
    "Name 2",
    "Name 3",
    "Name 4",
    "Name 5",
    "Name 6",
    "Name type",
    "Regime Name",
]
OPTIONAL_COLUMNS = [
    "Alias strength",
    "Name non-latin script",
    "D.O.B",
    "Nationality(/ies)",
    "Date Designated",
    "Last Updated",
]

_MONTHS = {
    m: i
    for i, m in enumerate(
        ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1
    )
}
_YEAR = re.compile(r"\b(1[89]\d\d|20\d\d)\b")


class UKSLFormatError(Exception):
    pass


@dataclass
class ParsedEntry:
    unique_id: str
    designation_type: str
    regime_name: str | None = None
    date_designated: str | None = None
    last_updated: str | None = None
    names: dict[str, tuple[str | None, str | None, bool]] = field(default_factory=dict)
    dobs_raw: list[str] = field(default_factory=list)
    nationalities: list[str] = field(default_factory=list)

    @property
    def dob_years(self) -> list[int]:
        years = {int(m) for raw in self.dobs_raw for m in _YEAR.findall(raw)}
        return sorted(years)


@dataclass
class ParsedList:
    list_date: date | None
    list_date_raw: str
    entries: list[ParsedEntry]


def parse_list_date(line: str) -> date | None:
    """Find a date in the metadata line. Accepts dd/mm/yyyy, yyyy-mm-dd, d Month yyyy,
    dd-Mon-yyyy. Returns None (and the raw line is kept) if none is recognisable."""
    if m := re.search(r"\b(\d{1,2})/(\d{1,2})/(\d{4})\b", line):
        d, mo, y = map(int, m.groups())
        return _safe_date(y, mo, d)
    if m := re.search(r"\b(\d{4})-(\d{2})-(\d{2})\b", line):
        y, mo, d = map(int, m.groups())
        return _safe_date(y, mo, d)
    if m := re.search(r"\b(\d{1,2})[ -]([A-Za-z]{3,9})[ -](\d{4})\b", line):
        mo = _MONTHS.get(m.group(2)[:3].lower())
        if mo:
            return _safe_date(int(m.group(3)), mo, int(m.group(1)))
    return None


def _safe_date(y: int, mo: int, d: int) -> date | None:
    try:
        return date(y, mo, d)
    except ValueError:
        return None


def _split_multi(value: str) -> list[str]:
    parts = re.split(r"\s*[|;]\s*|\s*\(\d+\)\s*", value)
    return [p.strip(" ,") for p in parts if p and p.strip(" ,")]


def parse_csv(text: str) -> ParsedList:
    text = text.lstrip("﻿")
    first_line, _, rest = text.partition("\n")
    first_line = first_line.strip().strip(",").strip('"')
    reader = csv.DictReader(io.StringIO(rest))
    header = reader.fieldnames or []
    missing = [c for c in REQUIRED_COLUMNS if c not in header]
    if missing:
        raise UKSLFormatError(
            f"UK Sanctions List CSV is missing expected columns {missing}. "
            "The published format may have changed; check the FCDO format guide."
        )

    entries: dict[str, ParsedEntry] = {}
    for row in reader:
        uid = (row.get("Unique ID") or "").strip()
        if not uid:
            continue
        entry = entries.get(uid)
        if entry is None:
            entry = entries[uid] = ParsedEntry(
                unique_id=uid,
                designation_type=(row.get("Designation Type") or "").strip(),
                regime_name=(row.get("Regime Name") or "").strip() or None,
                date_designated=(row.get("Date Designated") or "").strip() or None,
                last_updated=(row.get("Last Updated") or "").strip() or None,
            )
        parts = [(row.get(f"Name {i}") or "").strip() for i in range(1, 7)]
        full = " ".join(p for p in parts if p)
        name_type = (row.get("Name type") or "").strip() or None
        strength = (row.get("Alias strength") or "").strip() or None
        if full and full not in entry.names:
            entry.names[full] = (name_type, strength, False)
        non_latin = (row.get("Name non-latin script") or "").strip()
        if non_latin and non_latin not in entry.names:
            entry.names[non_latin] = ("Non-latin script", None, True)
        for dob in _split_multi(row.get("D.O.B") or ""):
            if dob not in entry.dobs_raw:
                entry.dobs_raw.append(dob)
        for nat in _split_multi(row.get("Nationality(/ies)") or ""):
            if nat not in entry.nationalities:
                entry.nationalities.append(nat)

    return ParsedList(parse_list_date(first_line), first_line, list(entries.values()))


def discover_csv_url(client: httpx.Client) -> str:
    """Find the CSV link on the GOV.UK publication page; fall back to the known URL."""
    try:
        resp = client.get(UKSL_PAGE_URL)
        resp.raise_for_status()
        if m := re.search(r'href="([^"]*UK-Sanctions-List\.csv[^"]*)"', resp.text):
            return m.group(1)
    except httpx.HTTPError:
        pass
    return UKSL_CSV_URL


def download_csv(client: httpx.Client | None = None) -> tuple[str, str]:
    """Returns (source_url, text)."""
    own = client is None
    client = client or httpx.Client(timeout=120.0, follow_redirects=True)
    try:
        url = discover_csv_url(client)
        resp = client.get(url)
        resp.raise_for_status()
        return url, resp.content.decode("utf-8-sig")
    finally:
        if own:
            client.close()


def store_list(db: Session, parsed: ParsedList, source_url: str, raw_text: str) -> SanctionsList:
    snapshot = SanctionsList(
        source_url=source_url,
        list_date=parsed.list_date,
        list_date_raw=parsed.list_date_raw,
        downloaded_at=datetime.now(UTC),
        sha256=hashlib.sha256(raw_text.encode("utf-8")).hexdigest(),
        entry_count=len(parsed.entries),
    )
    db.add(snapshot)
    db.flush()
    name_count = 0
    for p in parsed.entries:
        entry = SanctionsEntry(
            list_id=snapshot.id,
            unique_id=p.unique_id,
            designation_type=p.designation_type,
            regime_name=p.regime_name,
            date_designated=p.date_designated,
            last_updated=p.last_updated,
            dob_years=p.dob_years,
            dobs_raw=p.dobs_raw,
            nationalities=p.nationalities,
        )
        for name, (name_type, strength, non_latin) in p.names.items():
            entry.names.append(
                SanctionsName(
                    list_id=snapshot.id,
                    name=name,
                    name_type=name_type,
                    alias_strength=strength,
                    is_non_latin=non_latin or not is_latin(name),
                )
            )
            name_count += 1
        db.add(entry)
    snapshot.name_count = name_count
    db.commit()
    return snapshot


def refresh(db: Session, client: httpx.Client | None = None) -> SanctionsList:
    url, text = download_csv(client)
    return store_list(db, parse_csv(text), url, text)


def load_file(db: Session, path: str, source_url: str | None = None) -> SanctionsList:
    """Load a CSV copied to disk. The snapshot records where it really came from: the
    local file name, not the GOV.UK URL, unless the caller states a source."""
    with open(path, encoding="utf-8-sig") as fh:
        text = fh.read()
    if source_url is None:
        source_url = f"local file: {Path(path).name}"
    return store_list(db, parse_csv(text), source_url, text)


def current_list(db: Session) -> SanctionsList | None:
    return db.scalars(select(SanctionsList).order_by(SanctionsList.id.desc()).limit(1)).first()
