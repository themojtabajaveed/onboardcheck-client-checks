"""Render a demo evidence pack from the invented test fixtures. No key, no network.

    python scripts/demo_pack.py            # writes out/demo_pack.html

Uses a throwaway SQLite database. Every company, person and sanctions entry in the
output is invented.
"""

import json
import sys
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import httpx  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

from app import models  # noqa: E402,F401
from app.ch_client import CompaniesHouseClient, RateLimiter  # noqa: E402
from app.db import Base  # noqa: E402
from app.evidence import build_context  # noqa: E402
from app.lookup import run_lookup  # noqa: E402
from app.sanctions import screen, uksl  # noqa: E402
from app.web import render  # noqa: E402
from tests.conftest import FAKE_UKSL, ch_fixture_path  # noqa: E402


def handler(request: httpx.Request) -> httpx.Response:
    p = ch_fixture_path(request.url.path)
    if p is None or not p.exists():
        return httpx.Response(404)
    return httpx.Response(200, json=json.loads(p.read_text()))


def main() -> int:
    engine = create_engine("sqlite+pysqlite:///:memory:")
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine, expire_on_commit=False)()
    snap = uksl.load_file(db, str(FAKE_UKSL), source_url="(invented test fixture)")
    client = CompaniesHouseClient(
        "demo", transport=httpx.MockTransport(handler), limiter=RateLimiter(sleep=lambda s: None)
    )
    number = sys.argv[1] if len(sys.argv) > 1 else "09999901"
    check = run_lookup(db, client, number, actor="demo")
    as_at = datetime(2026, 10, 21, 12, 0, tzinfo=UTC)
    for s in check.sources:
        s.fetched_at = as_at
    scr = screen.run_screening(db, check, snap, 88, "demo")
    # Two illustrative decisions; the rest stay pending, as they would for a real reviewer.
    for h in scr.hits:
        if h.party.role == "company":
            screen.record_decision(
                db, h, "false_match", "A. Reviewer",
                "Fixture story: the designated entity is registered in Ruritania; this company "
                "is registered in England and Wales with different officers.",
            )  # fmt: skip
        elif h.party.role == "psc" and not h.party.is_individual:
            screen.record_decision(
                db, h, "confirmed_match", "A. Reviewer",
                "Fixture story: name and country of registration agree with the designated "
                "entity. Escalated to the MLRO.",
            )  # fmt: skip
    out = ROOT / "out" / "demo_pack.html"
    out.parent.mkdir(exist_ok=True)
    out.write_text(render("evidence.html", **build_context(check)), encoding="utf-8")
    print(f"Wrote {out.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
