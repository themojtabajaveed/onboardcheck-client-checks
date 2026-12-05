"""Run lookup + sanctions screen + evidence pack for the companies in companies.txt.

Needs COMPANIES_HOUSE_API_KEY and network access to Companies House and GOV.UK,
so it is not run in CI. Writes one HTML pack and one raw-JSON bundle per company
to ./out. Run `alembic upgrade head` first.

    python scripts/run_five.py [--companies companies.txt] [--uksl-file path.csv]
"""

import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.ch_client import CompaniesHouseClient, CompaniesHouseError  # noqa: E402
from app.config import get_settings  # noqa: E402
from app.db import get_session  # noqa: E402
from app.evidence import build_context, create_check  # noqa: E402
from app.sanctions import uksl  # noqa: E402
from app.web import render  # noqa: E402

LIMIT = 5


def read_numbers(path: Path) -> list[str]:
    numbers = []
    for line in path.read_text().splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            numbers.append(line)
    return numbers


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--companies", default=str(ROOT / "companies.txt"))
    ap.add_argument("--out", default=str(ROOT / "out"))
    ap.add_argument("--uksl-file", help="load this UKSL CSV instead of downloading")
    ap.add_argument("--refresh-list", action="store_true", help="download a fresh UKSL copy")
    args = ap.parse_args(argv)

    settings = get_settings()
    if settings.demo_mode:
        # Real companies in the demo database would appear under SAMPLE DATA banners.
        print(
            "Demo mode is on (ONBOARDCHECK_DEMO=1). Real lookups never go into the demo "
            "database. Nothing was run.",
            file=sys.stderr,
        )
        return 2
    if not settings.companies_house_api_key:
        print("COMPANIES_HOUSE_API_KEY is not set. Nothing was run.", file=sys.stderr)
        return 2

    numbers = read_numbers(Path(args.companies))[:LIMIT]
    if not numbers:
        print("No company numbers found.", file=sys.stderr)
        return 2
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    db = get_session()
    snapshot = uksl.current_list(db)
    if args.uksl_file:
        snapshot = uksl.load_file(db, args.uksl_file)
    elif snapshot is None or args.refresh_list:
        print("Downloading the UK Sanctions List from GOV.UK ...")
        snapshot = uksl.refresh(db)
    print(
        f"UKSL snapshot {snapshot.id}: list date "
        f"{snapshot.list_date or snapshot.list_date_raw}, {snapshot.entry_count} designations"
    )

    failures = 0
    with CompaniesHouseClient(settings.companies_house_api_key) as client:
        for number in numbers:
            try:
                check = create_check(db, client, number, actor="run_five.py")
            except CompaniesHouseError as e:
                db.rollback()
                failures += 1
                print(f"{number}: FAILED ({e})")
                continue
            ctx = build_context(check)
            slug = re.sub(r"[^A-Za-z0-9]+", "_", check.company_name or "").strip("_")[:40]
            pack = out / f"{check.company_number}_{slug}.html"
            pack.write_text(render("evidence.html", **ctx), encoding="utf-8")
            raw = out / f"{check.company_number}_sources.json"
            raw.write_text(
                json.dumps(
                    [
                        {
                            "kind": s.kind,
                            "api_url": s.api_url,
                            "http_status": s.http_status,
                            "fetched_at": s.fetched_at.isoformat(),
                            "raw_json": s.raw_json,
                        }
                        for s in check.sources
                    ],
                    indent=2,
                ),
                encoding="utf-8",
            )
            print(
                f"{check.company_number} {check.company_name}: {ctx['hit_count']} candidate "
                f"hit(s), score {ctx['score']} -> {pack.resolve()}"
            )
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
