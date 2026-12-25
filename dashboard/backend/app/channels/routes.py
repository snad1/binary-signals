"""/api/channels: the global list of signal sources (Epic 4).

Everyone signed in sees the list and switches trading per channel on their own PO accounts (`owned()`); only the
owner adds, edits, onboards, archives or deletes channels, and switches Reverse (trade the opposite direction) and
Instant entry (first order as soon as the signal is seen) per account and channel. A channel starts `onboarding`
(recorded, never traded) and
becomes `recording` (tradeable) only through "mark ready": step-up 2FA plus enough pasted samples that the recorder's
own parser reads as signals. Archived channels are never tradeable and lose their per-account switches.
Nothing here touches the recorder or the bot yet: they keep reading their own files until Epic 8.
"""
import json
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Query, Request
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .. import clock
from ..accounts import real as real_trading
from ..auth.core import AuthError, Client, audit
from ..auth.deps import DB, Auth, ClientInfo, OwnerAuth, UserAuth, check_recent_2fa, owned
from ..auth.schemas import OkOut
from ..models import AccountChannel, Channel, ChannelSample, PoAccount, User
from . import fields, parsing, recorder_config
from .schemas import (
    MAX_SAMPLE_LEN,
    MAX_SAMPLES_PER_REQUEST,
    ChannelCreateIn,
    ChannelOut,
    ChannelPatchIn,
    ChannelsMetaOut,
    ExportOut,
    Nudge,
    PoExport,
    PreviewIn,
    SampleIn,
    SampleOut,
    SamplesIn,
    SamplesOut,
    ToggleIn,
    TradingAccount,
    TradingOut,
)

router = APIRouter(prefix="/api/channels", tags=["channels"])

PARSE_FIELDS = ("tz", "format", "templates", "expiry_s", "max_mg", "unmarked_otc")


def _bad(code: str, e: Exception) -> AuthError:
    return AuthError(400, code, str(e))


def _tz(raw: str) -> str:
    try:
        return fields.normalize_tz(raw)
    except fields.BadField as e:
        raise _bad("invalid_tz", e) from None


def _templates(fmt: str, raw: list[str]) -> list[str]:
    """Templates belong to the `custom` format only, and it needs at least one."""
    if fmt != "custom":
        return []
    try:
        out = fields.check_templates(raw)
    except fields.BadField as e:
        raise _bad("invalid_template", e) from None
    if not out:
        raise AuthError(400, "invalid_template", "A custom format needs at least one template.")
    return out


def _tradeable(ch: Channel) -> bool:
    return ch.status == "recording" and ch.chat_id is not None


def _out(ch: Channel, samples: int) -> ChannelOut:
    return ChannelOut(id=ch.id, peer=ch.peer, chat_id=ch.chat_id, label=ch.label, tz=ch.tz, format=ch.format,
                      templates=list(ch.templates), expiry_s=ch.expiry_s, max_mg=ch.max_mg,
                      unmarked_otc=ch.unmarked_otc, incoming_only=ch.incoming_only, status=ch.status,
                      is_bot_chat=fields.is_bot_chat(ch.peer), tradeable=_tradeable(ch),
                      nudge=Nudge(**ch.nudge) if ch.nudge else None, samples=samples, created_at=ch.created_at,
                      ready_at=ch.ready_at, archived_at=ch.archived_at)


def _sample_count(db: Session, channel_id: int) -> int:
    return db.scalar(select(func.count()).select_from(ChannelSample).where(ChannelSample.channel_id == channel_id))


def _load(db: Session, channel_id: int, lock: bool = False) -> Channel:
    q = select(Channel).where(Channel.id == channel_id)
    ch = db.scalar(q.with_for_update() if lock else q)
    if ch is None:
        raise AuthError(404, "not_found", "No such channel.")
    return ch


def _audit(db: Session, action: str, client: Client, auth: Auth, ch: Channel, **extra) -> None:
    audit(db, action, client, auth.user.id, channel=ch.id, label=ch.label, chat_id=ch.chat_id, **extra)


def _taken(db: Session, peer: str, chat_id: str | None, exclude: int | None = None) -> None:
    cond = Channel.peer == peer if chat_id is None else (Channel.peer == peer) | (Channel.chat_id == chat_id)
    q = select(Channel).where(cond)
    if exclude is not None:
        q = q.where(Channel.id != exclude)
    other = db.scalar(q)
    if other is not None:
        hint = " It is archived: restore it instead." if other.status == "archived" else ""
        raise AuthError(409, "exists", f"This chat is already in the list as \"{other.label}\".{hint}")


def _parse_dict(ch: Channel) -> dict[str, Any]:
    return {k: getattr(ch, k) for k in PARSE_FIELDS}


def _posted(s: SampleIn) -> datetime:
    if s.posted_at is None:
        return clock.now()
    return s.posted_at if s.posted_at.tzinfo else s.posted_at.replace(tzinfo=UTC)


def _samples_out(request: Request, db: Session, ch: Channel) -> SamplesOut:
    rows = db.scalars(select(ChannelSample).where(ChannelSample.channel_id == ch.id).order_by(ChannelSample.id))
    cfg = _parse_dict(ch)
    out = [SampleOut(id=r.id, text=r.text, posted_at=r.posted_at, parsed=parsing.preview(r.text, r.posted_at, cfg))
           for r in rows]
    ok = sum(1 for s in out if s.parsed.ok)
    needed = request.app.state.settings.channel_ready_min_samples
    blockers = []
    if ch.status != "onboarding":
        blockers.append("Only an onboarding channel can be marked ready." if ch.status == "archived"
                        else "Already ready.")
    if ch.chat_id is None:
        blockers.append("Add the numeric chat id first: the bot matches signals by id.")
    if ok < needed:
        blockers.append(f"{needed - ok} more sample(s) must parse as signals ({ok} of {needed}).")
    return SamplesOut(channel_id=ch.id, samples=out, parsed_ok=ok, needed=needed, can_mark_ready=not blockers,
                      blockers=blockers)


@router.get("/meta", response_model=ChannelsMetaOut)
def meta(request: Request, auth: UserAuth) -> ChannelsMetaOut:
    return ChannelsMetaOut(formats=["generic", "po_signal_bot", "custom"],
                           statuses=["recording", "onboarding", "archived"],
                           min_ready_samples=request.app.state.settings.channel_ready_min_samples,
                           max_sample_len=MAX_SAMPLE_LEN, max_samples_per_request=MAX_SAMPLES_PER_REQUEST)


@router.get("", response_model=list[ChannelOut])
def list_channels(auth: UserAuth, db: DB, archived: bool = Query(False, description="include archived")
                  ) -> list[ChannelOut]:
    counts = (select(ChannelSample.channel_id, func.count().label("n")).group_by(ChannelSample.channel_id)
              .subquery())
    q = select(Channel, func.coalesce(counts.c.n, 0)).outerjoin(counts, counts.c.channel_id == Channel.id)
    if not archived:
        q = q.where(Channel.status != "archived")
    return [_out(ch, n) for ch, n in db.execute(q.order_by(Channel.id))]


@router.get("/trading", response_model=TradingOut)
def trading(auth: UserAuth, db: DB) -> TradingOut:
    """The caller's PO accounts (the owner: everyone's) with the channels each one trades, the reversed and the
    instant ones."""
    accounts = db.execute(owned(select(PoAccount, User.email).join(User, User.id == PoAccount.user_id), PoAccount,
                                auth.user).order_by(User.email, PoAccount.id)).all()
    ids = [a.id for a, _ in accounts]
    on: dict[int, list[int]] = {i: [] for i in ids}
    rev: dict[int, list[int]] = {i: [] for i in ids}
    inst: dict[int, list[int]] = {i: [] for i in ids}
    if ids:
        rows = db.execute(select(AccountChannel.account_id, AccountChannel.channel_id, AccountChannel.reverse,
                                 AccountChannel.instant)
                          .join(Channel, Channel.id == AccountChannel.channel_id)
                          .where(AccountChannel.account_id.in_(ids), Channel.status == "recording")
                          .order_by(AccountChannel.channel_id))
        for aid, cid, reverse, instant in rows:
            on[aid].append(cid)
            if reverse:
                rev[aid].append(cid)
            if instant:
                inst[aid].append(cid)
    return TradingOut(accounts=[TradingAccount(id=a.id, label=a.label, kind=a.kind, enabled=a.enabled,
                                               user_id=a.user_id, user_email=email, channel_ids=on[a.id],
                                               reversed_channel_ids=rev[a.id], instant_channel_ids=inst[a.id])
                                for a, email in accounts])


def account_channel_map(db: Session, account_id: int) -> dict[str, str]:
    """{bare chat id: label} of the ready channels an account trades: the po-demo config.json `channels` map."""
    rows = db.execute(select(Channel.chat_id, Channel.label)
                      .join(AccountChannel, AccountChannel.channel_id == Channel.id)
                      .where(AccountChannel.account_id == account_id, Channel.status == "recording",
                             Channel.chat_id.is_not(None)).order_by(Channel.id)).all()
    return {cid: label for cid, label in rows}


def account_reversed_channels(db: Session, account_id: int) -> list[str]:
    """Bare chat ids of the ready channels an account trades with Reverse on (a subset of account_channel_map)."""
    return _flagged_channels(db, account_id, AccountChannel.reverse)


def account_instant_channels(db: Session, account_id: int) -> list[str]:
    """Bare chat ids of the ready channels an account trades with Instant entry on."""
    return _flagged_channels(db, account_id, AccountChannel.instant)


def _flagged_channels(db: Session, account_id: int, flag: Any) -> list[str]:
    return list(db.scalars(select(Channel.chat_id)
                           .join(AccountChannel, AccountChannel.channel_id == Channel.id)
                           .where(AccountChannel.account_id == account_id, flag.is_(True),
                                  Channel.status == "recording", Channel.chat_id.is_not(None))
                           .order_by(Channel.id)))


@router.get("/export", response_model=ExportOut)
def export(auth: OwnerAuth, db: DB) -> ExportOut:
    """What recorder/config.yaml `channels:` and each account's po-demo `channels` would hold. Changes nothing."""
    now = clock.now()
    entries, warnings = [], []
    for _, entry, warn in recorder_config.recorder_channels(db, now):
        entries.append(entry)
        warnings.extend(warn)
    po = []
    rows = db.execute(select(PoAccount, User.email).join(User, User.id == PoAccount.user_id)
                      .order_by(User.email, PoAccount.id)).all()
    for a, email in rows:
        mapping = account_channel_map(db, a.id)
        cfg: dict[str, Any] = {"channels": mapping}
        if a.kind == "demo" and (rev := account_reversed_channels(db, a.id)):
            cfg["reversed_channels"] = rev
        if a.kind == "demo" and (inst := account_instant_channels(db, a.id)):
            cfg["instant_channels"] = inst
        po.append(PoExport(account_id=a.id, account_label=a.label, user_email=email, channels=mapping,
                           config_json=json.dumps(cfg, indent=2, ensure_ascii=False)))
    return ExportOut(recorder_yaml=recorder_config.dump_yaml(entries), po_demo=po, warnings=warnings)


@router.post("", response_model=ChannelOut, status_code=201)
def create_channel(body: ChannelCreateIn, auth: OwnerAuth, db: DB, client: ClientInfo) -> ChannelOut:
    """New channels start onboarding: recorded, never traded until marked ready."""
    try:
        target = fields.parse_target(body.link)
    except fields.BadField as e:
        raise _bad("invalid_link", e) from None
    _taken(db, target.peer, target.chat_id)
    ch = Channel(peer=target.peer, chat_id=target.chat_id, label=body.label, tz=_tz(body.tz), format=body.format,
                 templates=_templates(body.format, body.templates), expiry_s=body.expiry_s, max_mg=body.max_mg,
                 unmarked_otc=body.unmarked_otc,
                 incoming_only=fields.is_bot_chat(target.peer) if body.incoming_only is None else body.incoming_only,
                 status="onboarding", created_at=clock.now())
    db.add(ch)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise AuthError(409, "exists", "This chat is already in the list.") from None
    _audit(db, "channel_created", client, auth, ch, peer=ch.peer, tz=ch.tz, format=ch.format)
    db.commit()
    return _out(ch, 0)


@router.patch("/{channel_id}", response_model=ChannelOut)
def update_channel(channel_id: int, body: ChannelPatchIn, auth: OwnerAuth, db: DB, client: ClientInfo
                   ) -> ChannelOut:
    """Rename freely. Changing how a READY channel's posts are parsed (timezone, format, templates, expiry, levels,
    OTC rule) changes what gets traded, so it needs step-up. The numeric id can only be set while onboarding."""
    ch = _load(db, channel_id, lock=True)
    new: dict[str, Any] = {}
    if body.label is not None:
        new["label"] = body.label
    if body.tz is not None:
        new["tz"] = _tz(body.tz)
    fmt = body.format or ch.format
    if body.format is not None or body.templates is not None:
        new["format"] = fmt
        new["templates"] = _templates(fmt, body.templates if body.templates is not None else list(ch.templates))
    for k in ("expiry_s", "max_mg", "unmarked_otc", "incoming_only"):
        v = getattr(body, k)
        if v is not None:
            new[k] = v
    if body.chat_id is not None:
        if ch.status != "onboarding":
            raise AuthError(409, "not_onboarding", "The chat id can only change while the channel is onboarding.")
        try:
            target = fields.target_from_id(body.chat_id)
        except fields.BadField as e:
            raise _bad("invalid_link", e) from None
        _taken(db, target.peer, target.chat_id, exclude=ch.id)
        new["peer"], new["chat_id"] = target.peer, target.chat_id
    changed = [k for k, v in new.items() if getattr(ch, k) != v]
    if ch.status == "recording" and set(changed) & set(PARSE_FIELDS):
        check_recent_2fa(auth)
    for k in changed:
        setattr(ch, k, new[k])
    if changed:
        _audit(db, "channel_updated", client, auth, ch, fields=changed)
        db.commit()
    return _out(ch, _sample_count(db, ch.id))


@router.post("/{channel_id}/preview", response_model=SamplesOut)
def preview(channel_id: int, body: PreviewIn, request: Request, auth: OwnerAuth, db: DB) -> SamplesOut:
    """Parse pasted samples without saving them, with the channel's settings or the form's unsaved ones."""
    ch = _load(db, channel_id)
    cfg = _parse_dict(ch)
    if body.tz is not None:
        cfg["tz"] = _tz(body.tz)
    for k in ("expiry_s", "max_mg", "unmarked_otc"):
        if getattr(body, k) is not None:
            cfg[k] = getattr(body, k)
    if body.format is not None or body.templates is not None:
        cfg["format"] = body.format or ch.format
        cfg["templates"] = _templates(cfg["format"],
                                      body.templates if body.templates is not None else list(ch.templates))
    out = [SampleOut(id=None, text=s.text, posted_at=_posted(s), parsed=parsing.preview(s.text, _posted(s), cfg))
           for s in body.samples]
    ok = sum(1 for s in out if s.parsed.ok)
    needed = request.app.state.settings.channel_ready_min_samples
    return SamplesOut(channel_id=ch.id, samples=out, parsed_ok=ok, needed=needed, can_mark_ready=False,
                      blockers=["Preview only: save the samples to count them."])


@router.get("/{channel_id}/samples", response_model=SamplesOut)
def list_samples(channel_id: int, request: Request, auth: OwnerAuth, db: DB) -> SamplesOut:
    return _samples_out(request, db, _load(db, channel_id))


@router.post("/{channel_id}/samples", response_model=SamplesOut, status_code=201)
def add_samples(channel_id: int, body: SamplesIn, request: Request, auth: OwnerAuth, db: DB,
                client: ClientInfo) -> SamplesOut:
    ch = _load(db, channel_id, lock=True)
    if ch.status == "archived":
        raise AuthError(409, "archived", "Restore the channel before adding samples.")
    limit = request.app.state.settings.channel_max_samples
    if _sample_count(db, ch.id) + len(body.samples) > limit:
        raise AuthError(409, "too_many_samples", f"A channel keeps at most {limit} samples. Delete some first.")
    for s in body.samples:
        db.add(ChannelSample(channel_id=ch.id, text=s.text, posted_at=_posted(s), created_at=clock.now(),
                             created_by=auth.user.id))
    _audit(db, "channel_samples_added", client, auth, ch, count=len(body.samples))
    db.commit()
    return _samples_out(request, db, ch)


@router.delete("/{channel_id}/samples/{sample_id}", response_model=SamplesOut)
def delete_sample(channel_id: int, sample_id: int, request: Request, auth: OwnerAuth, db: DB,
                  client: ClientInfo) -> SamplesOut:
    ch = _load(db, channel_id, lock=True)
    s = db.scalar(select(ChannelSample).where(ChannelSample.id == sample_id, ChannelSample.channel_id == ch.id))
    if s is None:
        raise AuthError(404, "not_found", "No such sample.")
    db.delete(s)
    _audit(db, "channel_sample_deleted", client, auth, ch, sample=sample_id)
    db.commit()
    return _samples_out(request, db, ch)


@router.post("/{channel_id}/ready", response_model=ChannelOut)
def mark_ready(channel_id: int, request: Request, auth: OwnerAuth, db: DB, client: ClientInfo) -> ChannelOut:
    """Onboarding -> recording (tradeable). Step-up 2FA, a numeric id, and at least CHANNEL_READY_MIN_SAMPLES
    stored samples that parse as signals with the channel's current settings."""
    check_recent_2fa(auth)
    ch = _load(db, channel_id, lock=True)
    state = _samples_out(request, db, ch)
    if not state.can_mark_ready:
        raise AuthError(409, "not_ready", " ".join(state.blockers))
    ch.status, ch.ready_at, ch.ready_by = "recording", clock.now(), auth.user.id
    _audit(db, "channel_ready", client, auth, ch, parsed_samples=state.parsed_ok)
    db.commit()
    return _out(ch, len(state.samples))


@router.post("/{channel_id}/archive", response_model=ChannelOut)
def archive(channel_id: int, auth: OwnerAuth, db: DB, client: ClientInfo) -> ChannelOut:
    """Hidden by default, never tradeable; every account's switch for it is removed. Samples and data are kept."""
    ch = _load(db, channel_id, lock=True)
    if ch.status != "archived":
        accounts = list(db.scalars(select(AccountChannel.account_id).where(AccountChannel.channel_id == ch.id)))
        db.execute(delete(AccountChannel).where(AccountChannel.channel_id == ch.id))
        previous = ch.status
        ch.status, ch.archived_at = "archived", clock.now()
        _audit(db, "channel_archived", client, auth, ch, was=previous, untoggled_accounts=accounts)
        db.commit()
    return _out(ch, _sample_count(db, ch.id))


@router.post("/{channel_id}/restore", response_model=ChannelOut)
def restore(channel_id: int, auth: OwnerAuth, db: DB, client: ClientInfo) -> ChannelOut:
    """Back to recording if it was marked ready before, else onboarding. Trading switches stay off."""
    ch = _load(db, channel_id, lock=True)
    if ch.status == "archived":
        ch.status = "recording" if ch.ready_at is not None else "onboarding"
        ch.archived_at = None
        _audit(db, "channel_restored", client, auth, ch, status=ch.status)
        db.commit()
    return _out(ch, _sample_count(db, ch.id))


@router.delete("/{channel_id}", response_model=OkOut)
def delete_channel(channel_id: int, auth: OwnerAuth, db: DB, client: ClientInfo) -> OkOut:
    """Only an onboarding channel with no samples (a mistake), with step-up. Anything else is archived instead."""
    check_recent_2fa(auth)
    ch = _load(db, channel_id, lock=True)
    if ch.status != "onboarding" or _sample_count(db, ch.id):
        raise AuthError(409, "not_deletable", "Only an onboarding channel without samples can be deleted. "
                                              "Archive it instead: its data is kept.")
    _audit(db, "channel_deleted", client, auth, ch, peer=ch.peer)
    db.delete(ch)
    db.commit()
    return OkOut()


@router.put("/{channel_id}/nudge", response_model=ChannelOut)
def set_nudge(channel_id: int, body: Nudge, auth: OwnerAuth, db: DB, client: ClientInfo) -> ChannelOut:
    """The start command the recorder resends to a bot chat that went quiet (bot chats only)."""
    ch = _load(db, channel_id, lock=True)
    if not fields.is_bot_chat(ch.peer):
        raise AuthError(409, "not_bot_chat", "Nudges go to bot chats only; the recorder never writes to channels.")
    try:
        cmd = fields.check_command(body.command)
    except fields.BadField as e:
        raise _bad("invalid_command", e) from None
    new = {"enabled": body.enabled, "command": cmd, "quiet_min": body.quiet_min, "min_gap_min": body.min_gap_min}
    if new != ch.nudge:
        _audit(db, "channel_nudge_updated", client, auth, ch, before=ch.nudge, after=new)
        ch.nudge = new
        db.commit()
    return _out(ch, _sample_count(db, ch.id))


@router.put("/{channel_id}/accounts/{account_id}", response_model=TradingAccount)
def toggle_trading(channel_id: int, account_id: int, body: ToggleIn, auth: UserAuth, db: DB,
                   client: ClientInfo) -> TradingAccount:
    """Switch trading of one channel on one of the caller's PO accounts. Only ready channels can be switched on;
    on a REAL account that needs step-up 2FA. Switching off never does."""
    row = db.execute(owned(select(PoAccount, User.email).join(User, User.id == PoAccount.user_id)
                           .where(PoAccount.id == account_id), PoAccount, auth.user)
                     .with_for_update(of=PoAccount)).first()
    if row is None:
        raise AuthError(404, "not_found", "No such Pocket Option account.")
    a, email = row
    ch = _load(db, channel_id)
    link = db.get(AccountChannel, (a.id, ch.id))
    if body.enabled and link is None:
        if not _tradeable(ch):
            raise AuthError(409, "not_tradeable", "Only ready channels can be traded. Finish onboarding first."
                            if ch.status != "archived" else "Archived channels are never traded.")
        if a.kind == "real":
            check_recent_2fa(auth)
        db.add(AccountChannel(account_id=a.id, channel_id=ch.id, created_at=clock.now()))
        _audit(db, "channel_trading_on", client, auth, ch, account=a.id, account_user=a.user_id, kind=a.kind)
        db.commit()
    elif not body.enabled and link is not None:
        db.delete(link)
        _audit(db, "channel_trading_off", client, auth, ch, account=a.id, account_user=a.user_id, kind=a.kind,
               **({"reverse_was_on": True} if link.reverse else {}),
               **({"instant_was_on": True} if link.instant else {}))
        db.commit()
    return _trading_row(db, a, email)


def _trading_row(db: Session, a: PoAccount, email: str) -> TradingAccount:
    links = db.execute(select(AccountChannel.channel_id, AccountChannel.reverse, AccountChannel.instant)
                       .join(Channel, Channel.id == AccountChannel.channel_id)
                       .where(AccountChannel.account_id == a.id, Channel.status == "recording")
                       .order_by(AccountChannel.channel_id)).all()
    return TradingAccount(id=a.id, label=a.label, kind=a.kind, enabled=a.enabled, user_id=a.user_id,
                          user_email=email, channel_ids=[cid for cid, _, _ in links],
                          reversed_channel_ids=[cid for cid, rev, _ in links if rev],
                          instant_channel_ids=[cid for cid, _, inst in links if inst])


def _switch_link(channel_id: int, account_id: int, db: Session, what: str) -> tuple[PoAccount, str, Channel,
                                                                                    AccountChannel]:
    """The locked account, its user's email, the channel and the link for a per-channel owner switch (Reverse,
    Instant entry): demo accounts, or REAL accounts while real trading is on; the account must trade the channel."""
    row = db.execute(select(PoAccount, User.email).join(User, User.id == PoAccount.user_id)
                     .where(PoAccount.id == account_id).with_for_update(of=PoAccount)).first()
    if row is None:
        raise AuthError(404, "not_found", "No such Pocket Option account.")
    a, email = row
    ch = _load(db, channel_id)
    if a.kind != "demo" and not (a.kind == "real" and real_trading.is_on(db, a)):
        raise AuthError(409, "demo_only", f"{what} is for demo accounts and for REAL accounts with real trading "
                                          "switched on. A tournament dry run follows its demo account's ladders.")
    link = db.get(AccountChannel, (a.id, ch.id), with_for_update=True)
    if link is None or ch.status != "recording":
        raise AuthError(409, "not_trading", "Switch trading of this channel on for this account first.")
    return a, email, ch, link


@router.put("/{channel_id}/accounts/{account_id}/reverse", response_model=TradingAccount)
def set_reverse(channel_id: int, account_id: int, body: ToggleIn, auth: OwnerAuth, db: DB,
                client: ClientInfo) -> TradingAccount:
    """Owner only, with step-up 2FA either way: trade this channel's signals on this DEMO account in the opposite
    direction (PUT becomes CALL and back). The account must already trade the channel. The bot applies it to
    ladders that start afterwards; a running ladder keeps its direction. Audited."""
    a, email, ch, link = _switch_link(channel_id, account_id, db, "Reverse")
    if link.reverse != body.enabled:
        check_recent_2fa(auth)
        link.reverse = body.enabled
        _audit(db, "channel_reverse_on" if body.enabled else "channel_reverse_off", client, auth, ch, account=a.id,
               account_user=a.user_id, kind=a.kind)
        db.commit()
    return _trading_row(db, a, email)


@router.put("/{channel_id}/accounts/{account_id}/instant", response_model=TradingAccount)
def set_instant(channel_id: int, account_id: int, body: ToggleIn, auth: OwnerAuth, db: DB,
                client: ClientInfo) -> TradingAccount:
    """Owner only, with step-up 2FA either way, the same rules as Reverse: place this channel's first order on this
    account as soon as the bot sees the signal instead of at its entry time. Later Martingale levels are unchanged.
    The bot applies it to ladders that start afterwards. Audited."""
    a, email, ch, link = _switch_link(channel_id, account_id, db, "Instant entry")
    if link.instant != body.enabled:
        check_recent_2fa(auth)
        link.instant = body.enabled
        _audit(db, "channel_instant_on" if body.enabled else "channel_instant_off", client, auth, ch, account=a.id,
               account_user=a.user_id, kind=a.kind)
        db.commit()
    return _trading_row(db, a, email)
