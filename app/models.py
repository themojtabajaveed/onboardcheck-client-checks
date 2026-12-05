"""Database tables.

Every fact shown to a reviewer traces back to a SourceRecord (raw JSON, URL, fetch time)
or to a SanctionsList snapshot (source URL, list date, download time).
"""

from datetime import UTC, date, datetime

from sqlalchemy import JSON, Date, DateTime, Float, ForeignKey, Integer, String, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base

JsonType = JSON().with_variant(JSONB(), "postgresql")


def utcnow() -> datetime:
    return datetime.now(UTC)


class Check(Base):
    """One onboarding check of one company."""

    __tablename__ = "checks"

    id: Mapped[int] = mapped_column(primary_key=True)
    company_number: Mapped[str] = mapped_column(String(16), index=True)
    company_name: Mapped[str | None] = mapped_column(String(300))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    sources: Mapped[list["SourceRecord"]] = relationship(
        back_populates="check", order_by="SourceRecord.id"
    )
    parties: Mapped[list["Party"]] = relationship(back_populates="check", order_by="Party.id")
    screenings: Mapped[list["Screening"]] = relationship(
        back_populates="check", order_by="Screening.id"
    )
    audit: Mapped[list["AuditEntry"]] = relationship(
        back_populates="check", order_by="AuditEntry.id"
    )
    flag_reviews: Mapped[list["FlagReview"]] = relationship(order_by="FlagReview.id")


class SourceRecord(Base):
    """A raw Companies House response, kept as fetched."""

    __tablename__ = "source_records"

    id: Mapped[int] = mapped_column(primary_key=True)
    check_id: Mapped[int] = mapped_column(ForeignKey("checks.id"), index=True)
    # profile | officers | pscs | psc_statements | filing_history_address | officer_appointments
    kind: Mapped[str] = mapped_column(String(40))
    api_url: Mapped[str] = mapped_column(Text)
    public_url: Mapped[str | None] = mapped_column(Text)
    http_status: Mapped[int] = mapped_column(Integer)
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    raw_json: Mapped[dict | None] = mapped_column(JsonType)

    check: Mapped[Check] = relationship(back_populates="sources")


class Party(Base):
    """A name screened against the sanctions list: the company, an officer or a PSC."""

    __tablename__ = "parties"

    id: Mapped[int] = mapped_column(primary_key=True)
    check_id: Mapped[int] = mapped_column(ForeignKey("checks.id"), index=True)
    source_record_id: Mapped[int] = mapped_column(ForeignKey("source_records.id"))
    role: Mapped[str] = mapped_column(String(20))  # company | officer | psc
    is_individual: Mapped[bool]
    name: Mapped[str] = mapped_column(String(300))
    detail: Mapped[str | None] = mapped_column(String(200))  # e.g. "director", PSC kind
    is_current: Mapped[bool] = mapped_column(default=True)
    dob_year: Mapped[int | None] = mapped_column(Integer)
    nationality: Mapped[str | None] = mapped_column(String(200))
    extra: Mapped[dict | None] = mapped_column(JsonType)

    check: Mapped[Check] = relationship(back_populates="parties")
    source: Mapped[SourceRecord] = relationship()


class SanctionsList(Base):
    """One downloaded snapshot of the UK Sanctions List."""

    __tablename__ = "sanctions_lists"

    id: Mapped[int] = mapped_column(primary_key=True)
    source_url: Mapped[str] = mapped_column(Text)
    list_date: Mapped[date | None] = mapped_column(Date)
    list_date_raw: Mapped[str | None] = mapped_column(Text)  # first line of the CSV, as is
    downloaded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    sha256: Mapped[str] = mapped_column(String(64))
    entry_count: Mapped[int] = mapped_column(Integer, default=0)
    name_count: Mapped[int] = mapped_column(Integer, default=0)


class SanctionsEntry(Base):
    """One designation (UKSL "Unique ID")."""

    __tablename__ = "sanctions_entries"

    id: Mapped[int] = mapped_column(primary_key=True)
    list_id: Mapped[int] = mapped_column(ForeignKey("sanctions_lists.id"), index=True)
    unique_id: Mapped[str] = mapped_column(String(40), index=True)
    designation_type: Mapped[str] = mapped_column(String(20))  # Individual | Entity | Ship
    regime_name: Mapped[str | None] = mapped_column(Text)
    date_designated: Mapped[str | None] = mapped_column(String(40))
    last_updated: Mapped[str | None] = mapped_column(String(40))
    dob_years: Mapped[list | None] = mapped_column(JsonType)
    dobs_raw: Mapped[list | None] = mapped_column(JsonType)
    nationalities: Mapped[list | None] = mapped_column(JsonType)

    names: Mapped[list["SanctionsName"]] = relationship(back_populates="entry")


class SanctionsName(Base):
    __tablename__ = "sanctions_names"

    id: Mapped[int] = mapped_column(primary_key=True)
    entry_id: Mapped[int] = mapped_column(ForeignKey("sanctions_entries.id"), index=True)
    list_id: Mapped[int] = mapped_column(ForeignKey("sanctions_lists.id"), index=True)
    name: Mapped[str] = mapped_column(Text)
    name_type: Mapped[str | None] = mapped_column(String(60))  # Primary name | ... | Alias
    alias_strength: Mapped[str | None] = mapped_column(String(60))
    is_non_latin: Mapped[bool] = mapped_column(default=False)

    entry: Mapped[SanctionsEntry] = relationship(back_populates="names")


class Screening(Base):
    """One run of all parties of a check against one list snapshot."""

    __tablename__ = "screenings"

    id: Mapped[int] = mapped_column(primary_key=True)
    check_id: Mapped[int] = mapped_column(ForeignKey("checks.id"), index=True)
    list_id: Mapped[int] = mapped_column(ForeignKey("sanctions_lists.id"))
    threshold: Mapped[float] = mapped_column(Float)
    run_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    parties_screened: Mapped[int] = mapped_column(Integer, default=0)

    check: Mapped[Check] = relationship(back_populates="screenings")
    sanctions_list: Mapped[SanctionsList] = relationship()
    hits: Mapped[list["Hit"]] = relationship(back_populates="screening", order_by="Hit.id")


class Hit(Base):
    """A candidate match. Never resolved automatically: a reviewer must decide."""

    __tablename__ = "hits"

    id: Mapped[int] = mapped_column(primary_key=True)
    screening_id: Mapped[int] = mapped_column(ForeignKey("screenings.id"), index=True)
    party_id: Mapped[int] = mapped_column(ForeignKey("parties.id"))
    entry_id: Mapped[int] = mapped_column(ForeignKey("sanctions_entries.id"))
    matched_name: Mapped[str] = mapped_column(Text)
    matched_name_type: Mapped[str | None] = mapped_column(String(60))
    matched_alias_strength: Mapped[str | None] = mapped_column(String(60))
    score: Mapped[float] = mapped_column(Float)
    token_set_score: Mapped[float] = mapped_column(Float)
    jaro_winkler_score: Mapped[float] = mapped_column(Float)
    dob_signal: Mapped[str] = mapped_column(String(20))  # match | mismatch | unknown
    nationality_signal: Mapped[str] = mapped_column(String(20))
    # pending | confirmed_match | false_match
    status: Mapped[str] = mapped_column(String(20), default="pending")
    reviewer: Mapped[str | None] = mapped_column(String(120))
    decision_note: Mapped[str | None] = mapped_column(Text)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Set when a re-screen carried an earlier reviewer decision over to this hit.
    carried_from_hit_id: Mapped[int | None] = mapped_column(ForeignKey("hits.id"))
    # Why an earlier decision was, or was not, carried over (shown to the reviewer).
    carry_note: Mapped[str | None] = mapped_column(Text)

    screening: Mapped[Screening] = relationship(back_populates="hits")
    party: Mapped[Party] = relationship()
    entry: Mapped[SanctionsEntry] = relationship()


class AuditEntry(Base):
    """Append-only log of what happened on a check and who decided what."""

    __tablename__ = "audit_log"

    id: Mapped[int] = mapped_column(primary_key=True)
    # Null for events that are not about one check: sign-in, failed sign-in, sign-out.
    check_id: Mapped[int | None] = mapped_column(ForeignKey("checks.id"), index=True)
    hit_id: Mapped[int | None] = mapped_column(ForeignKey("hits.id"))
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    actor: Mapped[str] = mapped_column(String(120))
    action: Mapped[str] = mapped_column(String(60))
    note: Mapped[str | None] = mapped_column(Text)

    check: Mapped[Check | None] = relationship(back_populates="audit")


class FlagReview(Base):
    """A reviewer's decision on a risk flag or Check. It never changes the score."""

    __tablename__ = "flag_reviews"

    id: Mapped[int] = mapped_column(primary_key=True)
    check_id: Mapped[int] = mapped_column(ForeignKey("checks.id"), index=True)
    rule_code: Mapped[str] = mapped_column(String(40))
    decision: Mapped[str] = mapped_column(String(30))  # proceed | escalate
    note: Mapped[str] = mapped_column(Text)
    reviewer: Mapped[str] = mapped_column(String(120))
    decided_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class User(Base):
    """A person who can sign in. Created only from the command line."""

    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(80), unique=True)
    display_name: Mapped[str] = mapped_column(String(120))
    password_hash: Mapped[str] = mapped_column(String(200))
    is_active: Mapped[bool] = mapped_column(default=True)
    failed_logins: Mapped[int] = mapped_column(Integer, default=0)
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class UserSession(Base):
    """A signed-in browser. The cookie holds a random token; only its keyed hash is stored."""

    __tablename__ = "user_sessions"

    id: Mapped[int] = mapped_column(primary_key=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    user: Mapped[User] = relationship()
