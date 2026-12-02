"""Command line.

`python -m app.cli create-owner --email you@example.com`: creates the one owner account. The password is read from the
terminal without echo and never printed or logged. 2FA is set up at the first sign-in in the browser.

`python -m app.cli import-channels --recorder-config <config.yaml> [--po-config <config.json>] [--account-id N]`:
imports the recorder's channels as ready, and the demo bot's traded channels onto the owner's PO account
(see app/channels/seed.py). Safe to run twice.

`python -m app.cli import-money-settings --po-config <config.json> --account-id N`: saves the money settings the
demo bot runs with that file as a new version of account N (see app/money/seed.py). Safe to run twice.
"""
import argparse
import getpass
import sys

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import clock
from .auth import policy
from .auth.schemas import InviteIn
from .auth.security import hash_password
from .channels.seed import import_channels
from .db import make_engine
from .models import AuditLog, User
from .money.seed import import_money_settings
from .settings import get_settings


def create_owner(db: Session, email: str, password: str) -> User:
    """Refuses when an owner already exists, so the command is one-time by design."""
    if db.scalar(select(User.id).where(User.role == "owner")) is not None:
        raise SystemExit("An owner account already exists. Invite other users from the dashboard.")
    if db.scalar(select(User.id).where(User.email == email)) is not None:
        raise SystemExit("A user with this email already exists.")
    user = User(email=email, password_hash=hash_password(password), role="owner", created_at=clock.now())
    db.add(user)
    db.flush()
    db.add(AuditLog(user_id=user.id, action="owner_created", detail={"via": "cli"}, at=clock.now()))
    db.commit()
    return user


def _read_password() -> str:
    first = getpass.getpass("Password (input hidden): ")
    if len(first) < policy.PASSWORD_MIN or len(first) > policy.PASSWORD_MAX:
        raise SystemExit(f"Use {policy.PASSWORD_MIN} to {policy.PASSWORD_MAX} characters.")
    if getpass.getpass("Same password again: ") != first:
        raise SystemExit("The two passwords differ. Nothing was created.")
    return first


def _database_url() -> str:
    url = get_settings().database_url
    if not url:
        raise SystemExit("DATABASE_URL is not set.")
    return url


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.cli")
    sub = parser.add_subparsers(dest="command", required=True)
    owner = sub.add_parser("create-owner", help="create the owner account (one time)")
    owner.add_argument("--email", required=True)
    imp = sub.add_parser("import-channels", help="import the recorder's channels and the bot's traded channels")
    imp.add_argument("--recorder-config", required=True, help="a copy of recorder/config.yaml")
    imp.add_argument("--po-config", help="a copy of the po-demo config.json (its channels map)")
    imp.add_argument("--account-id", type=int, help="the owner's PO account to switch the channels on for")
    money = sub.add_parser("import-money-settings", help="import the demo bot's money settings into one PO account")
    money.add_argument("--po-config", required=True, help="a copy of the po-demo config.json")
    money.add_argument("--account-id", type=int, required=True, help="the PO account to save them on")
    args = parser.parse_args(argv)

    if args.command in ("import-channels", "import-money-settings"):
        engine = make_engine(_database_url())
        try:
            with Session(engine, expire_on_commit=False) as db:
                if args.command == "import-channels":
                    report = import_channels(db, args.recorder_config, args.po_config, args.account_id)
                else:
                    report = import_money_settings(db, args.po_config, args.account_id)
        finally:
            engine.dispose()
        for line in report.lines():
            print(line, file=sys.stderr)
        return 0

    url = _database_url()
    try:
        email = InviteIn(email=args.email).email
    except ValueError:
        raise SystemExit("That email address does not look valid.") from None
    password = _read_password()
    engine = make_engine(url)
    try:
        with Session(engine, expire_on_commit=False) as db:
            user = create_owner(db, email, password)
    finally:
        engine.dispose()
    print(f"Owner {user.email} created. Sign in at /login and set up 2FA.", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
