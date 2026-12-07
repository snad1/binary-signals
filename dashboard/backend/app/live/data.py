"""Per-account bot data (Epic 8 phase B): where each PO account's po_demo.db lives and who may read it.

Each supervisor worker writes its own database: the legacy account (today's bot, PO_DEMO_LEGACY_ACCOUNT_ID) in
PO_DEMO_DB, every other account in `<dir of PO_DEMO_DB>/accounts/<id>/po_demo.db`, all inside the one read-only
mount. The bot records the owning account in each database (meta `account_id`); a copy whose owner is another
account is never shown. Who sees what: the owner every account, a user only their own (another user's account id
answers 404, as if it did not exist). An owner request without an account id reads PO_DEMO_DB as before, so the
single-bot setup keeps working with no account in Postgres.
"""
import logging
import os
import sqlite3
import threading
from dataclasses import dataclass

from fastapi import Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..auth.core import AuthError
from ..auth.deps import Auth, get_db, owned
from ..models import BotStatus, PoAccount
from ..settings import Settings
from ..snapshot import Snapshot, ro_uri

log = logging.getLogger(__name__)

ACCOUNTS_DIR = "accounts"


def account_db_path(settings: Settings, account_id: int) -> str | None:
    """The account's po_demo.db on the mount, or None when no worker has written one yet."""
    root = os.path.dirname(os.path.abspath(settings.po_demo_db))
    path = os.path.join(root, ACCOUNTS_DIR, str(int(account_id)), "po_demo.db")
    if os.path.exists(path):
        return path
    if account_id == settings.po_demo_legacy_account_id:
        return settings.po_demo_db
    return None


def copied_chats(db: Session, account_id: int) -> list[str] | None:
    """The chats the account's bot copies when it runs on dashboard settings: the channels switched on for it
    (po_account_channels). None when its bot reports file mode or has never reported (file mode sends no status):
    callers then fall back to the chats in the bot's own signals_seen."""
    from ..channels.routes import account_channel_map

    row = db.get(BotStatus, account_id)
    if row is None or row.source == "file":
        return None
    return sorted(account_channel_map(db, account_id))


def owner_of(path: str) -> int | None:
    """The account recorded in a po_demo.db copy (meta account_id), None for a database from before phase B."""
    con = sqlite3.connect(ro_uri(path), uri=True, timeout=5)
    try:
        row = con.execute("SELECT v FROM meta WHERE k='account_id'").fetchone()
    except sqlite3.Error:
        return None
    finally:
        con.close()
    try:
        return int(row[0]) if row else None
    except (TypeError, ValueError):
        return None


def belongs_to(path: str, account_id: int, settings: Settings) -> bool:
    """True when a snapshot copy may be shown as this account's: its recorded owner is the account, or it has no
    owner recorded yet and it is the legacy account's database."""
    owner = owner_of(path)
    if owner is None:
        return account_id == settings.po_demo_legacy_account_id
    if owner != account_id:
        log.warning("bot data for account %s is recorded as account %s; not shown", account_id, owner)
    return owner == account_id


class AccountSnapshots:
    """Snapshot per account and purpose, created on first use. The legacy account reuses the app's existing
    copies (`legacy`), so /api/health and the old single-bot behaviour see the same file."""

    def __init__(self, settings: Settings, name: str, max_age_s: float, legacy: Snapshot):
        self.settings = settings
        self.name = name
        self.max_age_s = max_age_s
        self.legacy = legacy
        self._by_path: dict[str, Snapshot] = {}
        self._lock = threading.Lock()

    def for_path(self, account_id: int, path: str) -> Snapshot:
        if path == self.settings.po_demo_db:
            return self.legacy
        with self._lock:
            snap = self._by_path.get(path)
            if snap is None:
                snap = Snapshot(f"{self.name}_{int(account_id)}", path, self.settings.snapshot_dir, self.max_age_s)
                self._by_path[path] = snap
            return snap


@dataclass
class Target:
    """The account a figures request is about, and its database path (None: no data written yet)."""
    account_id: int
    path: str | None
    label: str | None = None
    kind: str = "demo"


def resolve(request: Request, auth: Auth, account_id: int | None) -> Target:
    """Which account's figures the caller gets. Owner without an id: the legacy database. A user without an id:
    their first account; with none, 403 `no_accounts`."""
    settings: Settings = request.app.state.settings
    if account_id is None and auth.user.role == "owner":
        return Target(settings.po_demo_legacy_account_id, settings.po_demo_db)
    maker = request.app.state.sessionmaker
    if maker is None:
        get_db(None)
    with maker() as db:
        a = _pick(db, auth, account_id)
        return Target(a.id, account_db_path(settings, a.id), a.label, a.kind)


def _pick(db: Session, auth: Auth, account_id: int | None) -> PoAccount:
    q = owned(select(PoAccount), PoAccount, auth.user)
    if account_id is None:
        a = db.scalar(q.order_by(PoAccount.id).limit(1))
        if a is None:
            raise AuthError(403, "no_accounts", "Add a Pocket Option account to see its bot figures here.")
        return a
    a = db.scalar(q.where(PoAccount.id == account_id))
    if a is None:
        raise AuthError(404, "not_found", "No such Pocket Option account.")
    return a
