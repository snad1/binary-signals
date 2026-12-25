"""/api/analytics: the Analytics page (Epic 7), its CSV export and the channels' claims.

Scoping is the Overview's (app.live.data): `account_id=N` is one PO account (the owner any, a user only their own,
404 otherwise); `account_id=all` is every account the caller may see added up (the owner: all of them, including
the legacy database; a user: their own); no id is the owner's legacy database or a user's first account. Every
query reads the 60 s snapshot copies, never the live files; rows are loaded once per snapshot refresh, and a result
is fresh for 60 s per (accounts, range, time zone), after which the old one is served while one background refresh
replaces it (so a 50k-ladder all-time view costs its computation once, not on every visit).

Fresh stats (app.stats): by default (`epoch=current`) each account's rows start at its newest fresh start, cut once
per computation from the cached rows, so Analytics, the volume panel, the Live cards and the CSV never count a ladder
that entered before it; `epoch=none` reads every ladder (archive periods and All time pass their own from/to).
"""
import time
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import Response
from sqlalchemy import select

from .. import clock
from ..auth.core import AuthError
from ..auth.deps import Auth, UserAuth, get_db, owned
from ..live.data import Target, account_db_path, belongs_to, resolve
from ..live.status import halted as halt_file_exists
from ..models import PoAccount
from ..settings import Settings
from ..snapshot import Snapshot, SourceUnavailable
from ..stats import epochs as stats_epochs
from ..summary import filter_range
from ..timeparse import BadInstant, parse_instant
from . import compute, export
from . import features as fx
from . import volume as vol
from .cache import RowsCache, TTLCache
from .claims import accuracy_claims, claims_report
from .schemas import Analytics, Claims, Volume, VolumeCurrent

router = APIRouter(prefix="/api/analytics", tags=["analytics"])

CACHE_TTL_S = 60.0
_EMPTY: tuple[list, list, list] = ([], [], [])
EPOCH_MODES = ("current", "none")
EPOCH_QUERY = Query("current", description="current: each account from its newest fresh start; none: every ladder")


def _state(app):
    """Per-app caches, created on first use so tests get a fresh set per app."""
    st = app.state
    if not hasattr(st, "analytics_cache"):
        st.analytics_cache = TTLCache(CACHE_TTL_S)
        st.analytics_rows = RowsCache()
    return st.analytics_cache, st.analytics_rows


def _range(from_: str | None, to: str | None) -> tuple[float | None, float | None]:
    try:
        start, end = parse_instant(from_), parse_instant(to)
    except BadInstant:
        raise HTTPException(422, "from/to must be a UTC epoch or an ISO 8601 date-time") from None
    if start is not None and end is not None and start >= end:
        raise HTTPException(422, "from must be before to")
    return start, end


def _tz(tz: str | None) -> str:
    if not tz or tz.upper() == "UTC":
        return "UTC"
    try:
        ZoneInfo(tz)
    except (ZoneInfoNotFoundError, ValueError):
        raise HTTPException(422, "tz must be UTC or an IANA time zone name") from None
    return tz


def epoch_mode(epoch: str) -> bool:
    """True for `epoch=current` (cut at the fresh start), False for `none`; 422 otherwise."""
    if epoch not in EPOCH_MODES:
        raise HTTPException(422, "epoch must be current or none")
    return epoch == "current"


class Cut:
    """Where each account's rows start for one request: its newest fresh start (`epoch=current`) or nowhere."""

    def __init__(self, app, ts: list[Target], epoch: str):
        self.by_account = stats_epochs.starts(app, [t.account_id for t in ts]) if epoch_mode(epoch) else {}
        self.at = {aid: e.started_at.timestamp() for aid, e in self.by_account.items()}

    def key(self) -> tuple:
        return tuple(sorted(self.at.items()))

    def apply(self, account_id: int, rows: tuple[list, list, list]) -> tuple[list, list, list]:
        at = self.at.get(account_id)
        return rows if at is None else filter_range(*rows, at, None)

    def newest(self) -> dict | None:
        """The newest fresh start in force for the response (the only one for a single account)."""
        es = sorted(self.by_account.values(), key=lambda e: (e.started_at, e.id))
        return stats_epochs.as_dict(es[-1]) if es else None


def targets(request: Request, auth: Auth, account: str | None) -> tuple[str, list[Target]]:
    """('account', [one]) or ('all', [every account the caller may see])."""
    if account is None or account == "":
        return "account", [resolve(request, auth, None)]
    if account != "all":
        try:
            aid = int(account)
        except ValueError:
            raise HTTPException(422, "account_id must be a number or 'all'") from None
        return "account", [resolve(request, auth, aid)]
    settings: Settings = request.app.state.settings
    legacy = Target(settings.po_demo_legacy_account_id, settings.po_demo_db)
    maker = request.app.state.sessionmaker
    is_owner = auth.user.role == "owner"
    if maker is None:
        if is_owner:
            return "all", [legacy]
        get_db(None)
    with maker() as db:
        # tournament accounts count in T units: never added to the demo and real dollars of the total
        accs = db.scalars(owned(select(PoAccount), PoAccount, auth.user).where(PoAccount.kind != "tournament")
                          .order_by(PoAccount.id)).all()
        out = [Target(a.id, account_db_path(settings, a.id), a.label, a.kind) for a in accs]
    if is_owner and legacy.account_id not in {t.account_id for t in out}:
        out.insert(0, legacy)
    if not out:
        raise AuthError(403, "no_accounts", "Add a Pocket Option account to see its bot figures here.")
    return "all", out


def _load(app, t: Target, since: float | None = None) -> tuple[tuple[list, list, list], float | None]:
    """The account's rows from its snapshot copy (empty when it has no data or the copy is another account's);
    with `since`, only the ladders from then on and their orders, read straight from the copy."""
    if t.path is None:
        return _EMPTY, None
    _, rows = _state(app)
    snap: Snapshot = app.state.po_accounts.for_path(t.account_id, t.path)
    path = snap.get()
    if not belongs_to(path, t.account_id, app.state.settings):
        return _EMPTY, snap.status().snapshot_at
    return (rows.load(path) if since is None else vol.load_recent(path, since)), snap.status().snapshot_at


def _gather(app, ts: list[Target], single: bool, since: float | None = None, cut: Cut | None = None):
    parts, unavailable, as_of = [], [], []
    for t in ts:
        try:
            rows, at = _load(app, t, since)
        except SourceUnavailable:
            if single:
                raise HTTPException(503, "The bot data is not readable right now; see /api/health") from None
            unavailable.append(t.account_id)
            continue
        parts.append((t, cut.apply(t.account_id, rows) if cut is not None else rows))
        if at is not None:
            as_of.append(at)
    return parts, unavailable, (min(as_of) if as_of else None)


def _accuracy(app) -> dict[int, int]:
    """signal id -> the source's own 'Accuracy: NN%' claim (PocketSignals cards), from the signals.db copy."""
    snap: Snapshot = app.state.signals
    try:
        path = snap.get()
    except SourceUnavailable:
        return {}
    cache, _ = _state(app)
    return cache.get_or_make(("accuracy", snap.status().snapshot_at), lambda: accuracy_claims(path))


@router.get("", response_model=Analytics)
def analytics(request: Request, auth: UserAuth,
              from_: str | None = Query(None, alias="from", description="UTC epoch seconds/ms or ISO 8601"),
              to: str | None = Query(None, description="exclusive end; UTC epoch seconds/ms or ISO 8601"),
              tz: str | None = Query(None, description="UTC (default) or an IANA zone, for days, hours, weekdays"),
              account_id: str | None = Query(None, description="a PO account id, or 'all' for the total"),
              epoch: str = EPOCH_QUERY) -> Analytics:
    """Every number of the retired 07:00 report for the range, plus charts data, per-asset rows, skip reasons and
    first-entry feature splits, for one account or the caller's all-accounts total."""
    start, end = _range(from_, to)
    zone = _tz(tz)
    scope, ts = targets(request, auth, account_id)
    cut = Cut(request.app, ts, epoch)
    single = scope == "account"
    cache, _ = _state(request.app)
    app = request.app

    def make() -> dict:
        """Runs on a miss and in the background refresh, so it reads the snapshots itself."""
        parts, unavailable, as_of = _gather(app, ts, single, cut=cut)
        accuracy = _accuracy(app)
        now = time.time()
        if single:
            t, (lad, ords, sigs) = parts[0]
            out = compute.analytics(lad, ords, sigs, start, end, now=now, tz=zone, accuracy=accuracy,
                                    halted=halt_file_exists(t.path) if t.path else False, data_as_of=as_of)
            out["summary"]["account_id"] = t.account_id
            return {**out, "scope": "account", "account_id": t.account_id, "accounts": None,
                    "unavailable": unavailable, "kind": t.kind, "unit": "T" if t.kind == "tournament" else "$"}
        out = compute.analytics_for_accounts([(t.account_id, rows) for t, rows in parts], start, end, now=now,
                                             tz=zone, accuracy=accuracy, data_as_of=as_of,
                                             halted=any(t.path and halt_file_exists(t.path) for t, _ in parts))
        labels = {t.account_id: t.label for t, _ in parts}
        for r in out["accounts"]:
            r["label"] = labels.get(r["account_id"])
        return {**out, "scope": "all", "account_id": None, "unavailable": unavailable}

    key = ("analytics", scope, tuple((t.account_id, t.path) for t in ts), start, end, zone, cut.key())
    return Analytics(**cache.get_or_make(key, make, stale_ok=True), min_n=fx.MIN_N, epoch=cut.newest())


def _volume_all(app, ts: list[Target], scope: str, start: float | None, end: float | None, zone: str, period: str,
                group: str, cut: Cut) -> dict:
    """Every volume row of the range (cached 60 s like the page); pages are cut from it."""
    cache, _ = _state(app)
    single = scope == "account"

    def make() -> dict:
        parts, unavailable, as_of = _gather(app, ts, single, cut=cut)
        labels = {t.account_id: t.label for t, _ in parts}
        out = vol.volume([(t.account_id, rows) for t, rows in parts], start, end, tz=zone, period=period,
                         group=group, labels=labels)
        kind = parts[0][0].kind if single and parts else None
        return {**out, "unavailable": unavailable, "data_as_of": as_of,
                "unit": "T" if kind == "tournament" else "$"}

    key = ("volume", scope, tuple((t.account_id, t.path) for t in ts), start, end, zone, period, group, cut.key())
    return cache.get_or_make(key, make, stale_ok=True)


def _period_group(period: str, group: str, scope: str) -> None:
    if period not in vol.PERIODS:
        raise HTTPException(422, "period must be day, week or month")
    if group not in vol.GROUPS:
        raise HTTPException(422, "group must be total, channel or account")
    if group == "account" and scope != "all":
        raise HTTPException(422, "group=account needs account_id=all")


@router.get("/volume", response_model=Volume)
def volume(request: Request, auth: UserAuth,
           from_: str | None = Query(None, alias="from", description="UTC epoch seconds/ms or ISO 8601"),
           to: str | None = Query(None, description="exclusive end; UTC epoch seconds/ms or ISO 8601"),
           tz: str | None = Query(None, description="UTC (default) or an IANA zone, for day/week/month edges"),
           account_id: str | None = Query(None, description="a PO account id, or 'all' for the total"),
           period: str = Query("day", description="day, week (ISO, Monday first) or month"),
           group: str = Query("total", description="total, channel, or account (with account_id=all)"),
           limit: int = Query(50, ge=1, le=500), offset: int = Query(0, ge=0), epoch: str = EPOCH_QUERY) -> Volume:
    """Traded volume (sum of every placed order's stake, all Martingale levels), orders, ladders, P&L, return on
    volume, deepest level and the biggest ladder per period, scoped like the Analytics page; newest period first,
    one page of rows at a time with the range's totals."""
    start, end = _range(from_, to)
    zone = _tz(tz)
    scope, ts = targets(request, auth, account_id)
    _period_group(period, group, scope)
    cut = Cut(request.app, ts, epoch)
    out = _volume_all(request.app, ts, scope, start, end, zone, period, group, cut)
    rows = out["rows"]
    return Volume(scope=scope, account_id=ts[0].account_id if scope == "account" else None,
                  unavailable=out["unavailable"], tz=zone, period=period, group=group, totals=out["totals"],
                  periods=out["periods"], rows=rows[offset:offset + limit], total_rows=len(rows), limit=limit,
                  offset=offset, data_as_of=out["data_as_of"], unit=out["unit"], epoch=cut.newest())


@router.get("/volume/current", response_model=VolumeCurrent)
def volume_current(request: Request, auth: UserAuth,
                   tz: str | None = Query(None, description="UTC (default) or an IANA zone, for the period edges"),
                   account_id: str | None = Query(None, description="a PO account id, or 'all' for the total"),
                   epoch: str = EPOCH_QUERY) -> VolumeCurrent:
    """Traded so far today, this ISO week (Monday first) and this month, counted like /volume, for the Live page
    cards; scoped like /volume. Reads only this month's (or week's) rows and caches the result 60 s per (accounts,
    zone, day), then serves it stale while it refreshes, so a polling page costs one small computation a minute."""
    zone = _tz(tz)
    scope, ts = targets(request, auth, account_id)
    cut = Cut(request.app, ts, epoch)
    cache, _ = _state(request.app)
    app = request.app
    starts = vol.period_starts(clock.now().timestamp(), zone)

    def make() -> dict:
        now = clock.now().timestamp()
        since = min(vol.period_starts(now, zone).values())
        parts, unavailable, as_of = _gather(app, ts, scope == "account", since=since, cut=cut)
        out = vol.current([(t.account_id, rows) for t, rows in parts], now, tz=zone)
        kind = parts[0][0].kind if scope == "account" and parts else None
        return {**out, "unavailable": unavailable, "data_as_of": as_of, "generated_at": now,
                "unit": "T" if kind == "tournament" else "$"}

    key = ("volume-current", scope, tuple((t.account_id, t.path) for t in ts), zone, starts["day"], cut.key())
    out = cache.get_or_make(key, make, stale_ok=True)
    return VolumeCurrent(**out, scope=scope, account_id=ts[0].account_id if scope == "account" else None, tz=zone,
                         epoch=cut.newest())


@router.get("/claims", response_model=Claims)
def claims(request: Request, auth: UserAuth,
           from_: str | None = Query(None, alias="from"), to: str | None = Query(None)) -> Claims:
    """The channels' own claimed results for the range (paper, unverified), from the signals.db copy. Channel
    data, not account figures: every signed-in user sees the channel list too."""
    start, end = _range(from_, to)
    snap: Snapshot = request.app.state.signals
    cache, _ = _state(request.app)

    def make() -> dict:
        try:
            path = snap.get()
        except SourceUnavailable:
            raise HTTPException(503, "The recorder data is not readable right now; see /api/health") from None
        return {**claims_report(path, start, end), "data_as_of": snap.status().snapshot_at}

    return Claims(**cache.get_or_make(("claims", start, end), make, stale_ok=True))


@router.get("/export/{kind}.csv", response_class=Response,
            responses={200: {"content": {"text/csv": {}}}})
def export_csv(kind: str, request: Request, auth: UserAuth,
               from_: str | None = Query(None, alias="from"), to: str | None = Query(None),
               account_id: str | None = Query(None), tz: str | None = Query(None),
               period: str = Query("day"), group: str = Query("total"), epoch: str = EPOCH_QUERY) -> Response:
    """Ladders or orders of the range as CSV, one `account_id` column, scoped like the page; or every row of the
    traded-volume table (`period`, `group`, `tz` as /volume, no paging) with the totals as the last row."""
    if kind not in ("ladders", "orders", "volume"):
        raise HTTPException(404, "Unknown export; use ladders.csv, orders.csv or volume.csv")
    start, end = _range(from_, to)
    scope, ts = targets(request, auth, account_id)
    cut = Cut(request.app, ts, epoch)
    if kind == "volume":
        zone = _tz(tz)
        _period_group(period, group, scope)
        out = _volume_all(request.app, ts, scope, start, end, zone, period, group, cut)
        rows, cols = [*out["rows"], out["totals"]], vol.COLUMNS
        who = "all" if scope == "all" else ts[0].account_id
        name = f"volume_{period}_{group}_{who}"
    else:
        parts, _, _ = _gather(request.app, ts, single=scope == "account", cut=cut)
        rows = []
        for t, (lad, ords, sigs) in parts:
            flad, fords, _ = filter_range(lad, ords, sigs, start, end)
            for r in (flad if kind == "ladders" else fords):
                rows.append({**r, "account_id": t.account_id})
        cols = export.LADDER_COLUMNS if kind == "ladders" else export.ORDER_COLUMNS
        name = f"{kind}_{'all' if scope == 'all' else parts[0][0].account_id if parts else 'none'}"
    name += f"_{int(start) if start is not None else 'start'}_{int(end) if end is not None else 'now'}.csv"
    return Response(export.to_csv(rows, cols), media_type="text/csv; charset=utf-8",
                     headers={"Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"})
