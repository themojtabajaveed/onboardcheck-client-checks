"""Create and manage sign-in accounts. This is the only way to add a user.

    python scripts/manage_users.py create alice --name "Alice Example"
    python scripts/manage_users.py set-password alice
    python scripts/manage_users.py unlock alice
    python scripts/manage_users.py disable alice
    python scripts/manage_users.py list
    python scripts/manage_users.py ref alice   # match failed sign-ins on the Activity page

Passwords are typed at a hidden prompt (twice) and stored only as an argon2 hash.
For scripted use, the password can be piped on standard input with --password-stdin.
Uses DATABASE_URL, or the demo database when ONBOARDCHECK_DEMO=1.
"""

import argparse
import getpass
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import select  # noqa: E402

from app import auth  # noqa: E402
from app.config import ConfigError  # noqa: E402
from app.db import get_session  # noqa: E402
from app.models import User  # noqa: E402


def _read_password(from_stdin: bool) -> str:
    if from_stdin:
        return sys.stdin.readline().rstrip("\n")
    first = getpass.getpass("New password: ")
    if first != getpass.getpass("Repeat password: "):
        raise SystemExit("Passwords do not match.")
    return first


def _get(db, username: str) -> User:
    user = db.scalars(select(User).where(User.username == username.lower())).first()
    if user is None:
        raise SystemExit(f"No user called {username!r}.")
    return user


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Manage OnboardCheck sign-in accounts.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("create")
    c.add_argument("username")
    c.add_argument("--name", help="display name shown on decisions (default: username)")
    c.add_argument("--password-stdin", action="store_true")
    p = sub.add_parser("set-password")
    p.add_argument("username")
    p.add_argument("--password-stdin", action="store_true")
    for name in ("unlock", "disable", "enable"):
        sub.add_parser(name).add_argument("username")
    sub.add_parser("list")
    sub.add_parser("ref").add_argument("username")
    args = ap.parse_args(argv)

    db = get_session()
    if args.cmd == "create":
        username = args.username.strip().lower()
        if not username.replace(".", "").replace("-", "").replace("_", "").isalnum():
            raise SystemExit("Use letters, digits, dots, hyphens or underscores for usernames.")
        if db.scalars(select(User).where(User.username == username)).first():
            raise SystemExit(f"User {username!r} already exists.")
        try:
            pw_hash = auth.hash_password(_read_password(args.password_stdin))
        except ValueError as e:
            raise SystemExit(str(e)) from None
        db.add(
            User(
                username=username,
                display_name=(args.name or username).strip(),
                password_hash=pw_hash,
            )
        )
        db.commit()
        print(f"Created user {username!r}.")
    elif args.cmd == "set-password":
        user = _get(db, args.username)
        try:
            user.password_hash = auth.hash_password(_read_password(args.password_stdin))
        except ValueError as e:
            raise SystemExit(str(e)) from None
        user.failed_logins, user.locked_until = 0, None
        auth.end_all_sessions(db, user)  # sign out everywhere
        db.commit()
        print(f"Password changed for {user.username!r}; existing sessions ended.")
    elif args.cmd == "unlock":
        user = _get(db, args.username)
        user.failed_logins, user.locked_until = 0, None
        db.commit()
        print(f"Unlocked {user.username!r}.")
    elif args.cmd in ("disable", "enable"):
        user = _get(db, args.username)
        user.is_active = args.cmd == "enable"
        if not user.is_active:
            auth.end_all_sessions(db, user)
        db.commit()
        print(f"{args.cmd.capitalize()}d {user.username!r}.")
    elif args.cmd == "ref":
        # Failed sign-ins are logged with this reference instead of the typed text. It is
        # keyed with ONBOARDCHECK_SECRET_KEY, so use the same key as the running app.
        try:
            print(f"typed-username ref {auth.username_ref(args.username)}")
        except ConfigError as e:
            raise SystemExit(str(e)) from None
    else:
        for u in db.scalars(select(User).order_by(User.username)):
            state = "active" if u.is_active else "disabled"
            until = auth._aware(u.locked_until)
            if until and until > auth._utcnow():  # an expired lock is no lock
                state += f", locked until {until:%Y-%m-%d %H:%M} UTC"
            print(f"{u.username:20} {u.display_name:30} {state}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
