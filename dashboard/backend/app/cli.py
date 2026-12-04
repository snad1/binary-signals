"""Command line.

`python -m app.cli create-owner --email you@example.com`: creates the one owner account. The password is read from the
terminal without echo and never printed or logged. 2FA is set up at the first sign-in in the browser.

`python -m app.cli import-channels --recorder-config <config.yaml> [--po-config <config.json>] [--account-id N]`:
imports the recorder's channels as ready, and the demo bot's traded channels onto the owner's PO account
(see app/channels/seed.py). Safe to run twice.

`python -m app.cli import-money-settings --po-config <config.json> --account-id N`: saves the money settings the
demo bot runs with that file as a new version of account N (see app/money/seed.py). Safe to run twice.

`python -m app.cli bot-token --account-id N [--revoke]`: creates (or rotates) the bot token of DEMO account N and
prints it ONCE on stdout, nothing else; pipe it straight into the bot's token file. Only its SHA-256 is stored.
`--revoke` deletes it. Needs shell access to the backend container, which only the owner has.

`python -m app.cli supervisor-token [--revoke]`: creates (or rotates) the po-demo supervisor's token (Epic 8 phase
B: list the accounts, get worker tokens, nothing else) and prints it ONCE on stdout, the same way.

`python -m app.cli recorder-token [--revoke]`: creates (or rotates) the signal recorder's token (Epic 9: read the
channel list it records, nothing else) and prints it ONCE on stdout, the same way.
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
from .botapi import tokens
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


def _bot_token(account_id: int, revoke: bool) -> int:
    """The token goes to stdout alone (so `> file` captures exactly it); every message goes to stderr."""
    engine = make_engine(_database_url())
    try:
        with Session(engine, expire_on_commit=False) as db:
            if revoke:
                gone = tokens.revoke(db, account_id)
                print("Bot token revoked." if gone else "This account had no bot token.", file=sys.stderr)
                return 0
            try:
                token, rotated = tokens.issue(db, account_id)
            except tokens.TokenError as e:
                raise SystemExit(str(e)) from None
    finally:
        engine.dispose()
    print(token)
    print(("Bot token rotated: the old one no longer works. " if rotated else "Bot token created. ")
          + "It is shown only this once.", file=sys.stderr)
    return 0


def _single_token(name: str, issue, revoke_fn, revoke: bool) -> int:
    """The one-per-dashboard tokens (supervisor, recorder), like _bot_token: the token alone on stdout, messages on
    stderr."""
    engine = make_engine(_database_url())
    try:
        with Session(engine, expire_on_commit=False) as db:
            if revoke:
                gone = revoke_fn(db)
                print(f"{name} token revoked." if gone else f"There was no {name.lower()} token.", file=sys.stderr)
                return 0
            token, rotated = issue(db)
    finally:
        engine.dispose()
    print(token)
    print((f"{name} token rotated: the old one no longer works. " if rotated else f"{name} token created. ")
          + "It is shown only this once.", file=sys.stderr)
    return 0


def _supervisor_token(revoke: bool) -> int:
    return _single_token("Supervisor", tokens.issue_supervisor, tokens.revoke_supervisor, revoke)


def _recorder_token(revoke: bool) -> int:
    return _single_token("Recorder", tokens.issue_recorder, tokens.revoke_recorder, revoke)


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
    bot = sub.add_parser("bot-token", help="create or rotate a DEMO account's bot token (printed once on stdout)")
    bot.add_argument("--account-id", type=int, required=True, help="the PO account the bot runs")
    bot.add_argument("--revoke", action="store_true", help="delete the token instead")
    sup = sub.add_parser("supervisor-token", help="create or rotate the po-demo supervisor's token (printed once)")
    sup.add_argument("--revoke", action="store_true", help="delete the token instead")
    rec = sub.add_parser("recorder-token", help="create or rotate the signal recorder's token (printed once)")
    rec.add_argument("--revoke", action="store_true", help="delete the token instead")
    args = parser.parse_args(argv)

    if args.command == "bot-token":
        return _bot_token(args.account_id, args.revoke)
    if args.command == "supervisor-token":
        return _supervisor_token(args.revoke)
    if args.command == "recorder-token":
        return _recorder_token(args.revoke)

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
