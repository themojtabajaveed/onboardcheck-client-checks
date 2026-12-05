"""Download the UK Sanctions List from GOV.UK (or load a local CSV) into the DB cache.

python scripts/load_uksl.py              # download
python scripts/load_uksl.py --file x.csv # load a copy you downloaded yourself
"""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config import get_settings  # noqa: E402
from app.db import get_session  # noqa: E402
from app.sanctions import uksl  # noqa: E402


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--file")
    args = ap.parse_args(argv)
    if get_settings().demo_mode:
        # The demo labels its list "invented"; a real list loaded here would be mislabelled.
        print(
            "Demo mode is on (ONBOARDCHECK_DEMO=1). Real sanctions data is never loaded "
            "into the demo database. Nothing was loaded.",
            file=sys.stderr,
        )
        return 2
    db = get_session()
    snap = uksl.load_file(db, args.file) if args.file else uksl.refresh(db)
    list_date = snap.list_date.isoformat() if snap.list_date else repr(snap.list_date_raw)
    print(
        f"Snapshot {snap.id}: list date {list_date}, "
        f"{snap.entry_count} designations, {snap.name_count} names, from {snap.source_url}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
