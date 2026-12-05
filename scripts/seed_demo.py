"""Set up demo mode: an empty demo database plus the invented sample sanctions list.

    python scripts/seed_demo.py            # create tables and load the sample list
    python scripts/seed_demo.py --reset    # wipe the demo database first
    python scripts/seed_demo.py --prerun   # also run the three sample checks

Always writes to the demo database (DEMO_DATABASE_URL, default out/demo.db), never to
DATABASE_URL. It creates no users: add one with
    ONBOARDCHECK_DEMO=1 python scripts/manage_users.py create demo --name "Demo Reviewer"
"""

import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app import models  # noqa: E402,F401
from app.config import ConfigError, get_settings  # noqa: E402
from app.db import Base, get_engine, get_session  # noqa: E402
from app.demo import (  # noqa: E402
    SAMPLE_CLIENTS,
    SAMPLE_LIST_SOURCE,
    DemoCompaniesHouseClient,
    sample_list_csv,  # noqa: E402
)
from app.evidence import create_check  # noqa: E402
from app.sanctions import uksl  # noqa: E402


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--reset", action="store_true", help="drop and recreate the demo tables")
    ap.add_argument("--prerun", action="store_true", help="run the three sample checks")
    args = ap.parse_args(argv)

    os.environ["ONBOARDCHECK_DEMO"] = "1"  # settings are read at call time, so this is enough
    try:
        settings = get_settings()  # refuses a demo database that is the real one
    except ConfigError as e:
        raise SystemExit(str(e)) from None
    if not settings.demo_mode:
        raise SystemExit("Could not switch to demo mode.")
    if settings.database_url.startswith("sqlite") and ":///" in settings.database_url:
        path = settings.database_url.split(":///", 1)[1]
        Path(ROOT / path if not os.path.isabs(path) else path).parent.mkdir(
            parents=True, exist_ok=True
        )

    engine = get_engine()
    if args.reset:
        Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    db = get_session()

    if uksl.current_list(db) is None:
        text = sample_list_csv()
        snap = uksl.store_list(db, uksl.parse_csv(text), SAMPLE_LIST_SOURCE, text)
        print(f"Loaded the invented sample list: {snap.entry_count} entries (SAMPLE DATA).")
    else:
        print("Sample list already loaded.")

    if args.prerun:
        with DemoCompaniesHouseClient() as client:
            for c in SAMPLE_CLIENTS:
                check = create_check(db, client, c["number"], "seed script (sample data)")
                print(f"Check #{check.id}: {check.company_name} (SAMPLE DATA)")

    print(
        "Demo database ready. Next: create a user (see this script's help), then run\n"
        "  ONBOARDCHECK_DEMO=1 ONBOARDCHECK_SECRET_KEY=... uvicorn app.main:app\n"
        "and open http://127.0.0.1:8000/demo"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
