"""Epic 8 phase A, internal bot API on the throwaway Postgres: bot tokens (CLI, hashing, rotation, revoke, REAL
refused), bearer auth and wrong account, the public app never serving /internal, the config payload equal to the
Channels and Money exports and accepted by the bot's own parser, ETag, status ingest with applied_at, and the Live
page's bot link (heartbeat, applied vs newest version, the 2-minute warning)."""
import hashlib

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text

from app import cli
from app import clock as app_clock
from app.botapi import tokens
from app.botapi.app import create_internal_app
from app.models import AccountChannel, BotControl, BotToken, Channel, PoAccount
from app.money import rules
from app.settings import get_settings
from authkit import code, make_user, sign_in
from conftest import make_settings
from po_demo import dashboard as bot_dashboard

BOT = "/internal/bot/accounts"


@pytest.fixture
def people(auth_app, clock):
    oid, osec = make_user(auth_app, "owner@x.io", role="owner")
    return {"owner": (oid, osec, sign_in(auth_app, clock, "owner@x.io", osec))}


@pytest.fixture
def internal(auth_app, tmp_path, po_db, signals_db, auth_db_url):
    app = create_internal_app(make_settings(tmp_path, po_db, signals_db, database_url=auth_db_url))
    yield TestClient(app)
    app.state.db.engine.dispose()


def account(app, user_id, label="Demo", kind="demo", enabled=True):
    with app.state.sessionmaker() as db:
        a = PoAccount(user_id=user_id, label=label, kind=kind, enabled=enabled, endpoints={"urls": []},
                      created_at=app_clock.now())
        db.add(a)
        db.commit()
        return a.id


def channel(app, chat_id, label, status="recording", accounts=()):
    with app.state.sessionmaker() as db:
        ch = Channel(peer=chat_id, chat_id=chat_id, label=label, status=status, created_at=app_clock.now())
        db.add(ch)
        db.flush()
        for a in accounts:
            db.add(AccountChannel(account_id=a, channel_id=ch.id))
        db.commit()
        return ch.id


def issue(app, acc):
    with app.state.sessionmaker() as db:
        return tokens.issue(db, acc)[0]


def auth(tok):
    return {"Authorization": f"Bearer {tok}"}


def step_up(c, sec, clock):
    clock.advance(seconds=30)
    assert c.post("/api/auth/step-up", json={"code": code(sec)}).status_code == 200


def status_body(**over):
    body = {"heartbeat_utc": 1.8e9, "connected": True, "demo_verified": True, "balance": 9876.5,
            "applied_version": None, "applied_money_version": 0, "applied_control_version": None,
            "state": "running", "source": "dashboard", "halted": False, "running": 0, "scheduled": 0,
            "note": None, "bot_version": "0.1.0"}
    return {**body, **over}


def test_cli_prints_the_token_once_and_stores_only_its_hash(auth_app, people, auth_db_url, monkeypatch, capsys):
    oid, _, _ = people["owner"]
    acc = account(auth_app, oid)
    real = account(auth_app, oid, "Real", kind="real")
    monkeypatch.setenv("DATABASE_URL", auth_db_url)
    get_settings.cache_clear()
    try:
        assert cli.main(["bot-token", "--account-id", str(acc)]) == 0
        out = capsys.readouterr()
        tok = out.out.strip()
        assert out.out == tok + "\n" and tok.startswith("bsb_") and len(tok) > 40
        assert "created" in out.err and tok not in out.err
        with pytest.raises(SystemExit, match="DEMO accounts only"):
            cli.main(["bot-token", "--account-id", str(real)])
        with pytest.raises(SystemExit, match="No Pocket Option account"):
            cli.main(["bot-token", "--account-id", "9999"])
        assert cli.main(["bot-token", "--account-id", str(acc)]) == 0
        tok2 = capsys.readouterr().out.strip()
        assert tok2 != tok
    finally:
        get_settings.cache_clear()
    with auth_app.state.sessionmaker() as db:
        rows = db.scalars(select(BotToken)).all()
        assert [(r.account_id, r.token_hash) for r in rows] == [(acc, hashlib.sha256(tok2.encode()).hexdigest())]
        dump = " ".join(str(d) for d in db.execute(text("SELECT detail FROM audit_log")).scalars())
        acts = db.execute(text("SELECT action FROM audit_log WHERE action LIKE 'bot_token%' ORDER BY id")).scalars()
        assert list(acts) == ["bot_token_created", "bot_token_rotated"]
    assert tok not in dump and tok2 not in dump


def test_bearer_auth_wrong_account_rotation_and_revoke(auth_app, people, internal):
    oid, _, _ = people["owner"]
    a, b = account(auth_app, oid, "A"), account(auth_app, oid, "B")
    ta, tb = issue(auth_app, a), issue(auth_app, b)
    assert internal.get(f"{BOT}/{a}/config", headers=auth(ta)).status_code == 200
    r = internal.get(f"{BOT}/{a}/config")
    assert r.status_code == 401 and r.json()["code"] == "bot_token_missing"
    r = internal.get(f"{BOT}/{a}/config", headers=auth("bsb_nope"))
    assert r.status_code == 401 and r.json()["code"] == "bot_token_invalid"
    r = internal.get(f"{BOT}/{a}/config", headers={"Authorization": f"Basic {ta}"})
    assert r.status_code == 401
    for path in (f"{BOT}/{b}/config", f"{BOT}/{b}/status"):
        r = internal.request("GET" if path.endswith("config") else "POST", path, headers=auth(ta),
                             json=None if path.endswith("config") else status_body())
        assert r.status_code == 403 and r.json()["code"] == "wrong_account"
    new = issue(auth_app, a)
    assert internal.get(f"{BOT}/{a}/config", headers=auth(ta)).status_code == 401
    assert internal.get(f"{BOT}/{a}/config", headers=auth(new)).status_code == 200
    with auth_app.state.sessionmaker() as db:
        assert tokens.revoke(db, a) is True and tokens.revoke(db, a) is False
        assert db.scalar(select(BotToken.last_used_at).where(BotToken.account_id == b)) is None
    assert internal.get(f"{BOT}/{a}/config", headers=auth(new)).status_code == 401
    assert internal.get(f"{BOT}/{b}/config", headers=auth(tb)).status_code == 200


def test_public_app_never_serves_internal_and_internal_app_has_no_api(auth_app, people, internal):
    oid, _, owner = people["owner"]
    acc = account(auth_app, oid)
    tok = issue(auth_app, acc)
    for c in (owner, TestClient(auth_app)):
        assert c.get(f"{BOT}/{acc}/config", headers=auth(tok)).status_code == 404
        assert c.post(f"{BOT}/{acc}/status", headers=auth(tok), json=status_body()).status_code == 404
        assert c.get("/internal/healthz").status_code == 404
    assert internal.get("/internal/healthz").json() == {"status": "ok"}
    for path in ("/api/healthz", "/api/live", "/api/docs", "/openapi.json"):
        assert internal.get(path).status_code == 404
    assert not [r for r in auth_app.routes if getattr(r, "path", "").startswith("/internal")]


def test_config_payload_equals_the_exports_and_passes_the_bots_parser(auth_app, people, internal, clock):
    oid, osec, owner = people["owner"]
    acc = account(auth_app, oid)
    tok = issue(auth_app, acc)
    channel(auth_app, "1940077808", "Magic Trader", accounts=[acc])
    channel(auth_app, "1385109737", "PocketSignals", accounts=[acc])
    channel(auth_app, "3669697680", "Evelyn", status="recording")
    r = internal.get(f"{BOT}/{acc}/config", headers=auth(tok))
    first = r.json()
    assert r.headers["etag"] == f'"{first["version"]}"'
    assert first["money"] == {"version": 0, "values": rules.defaults()}
    new_vals = {**rules.defaults(), "base_stake": 2.0, "max_level": 5, "exposure_cap": 300.0}
    r = owner.put(f"/api/money/{acc}", json={"values": new_vals, "expected_version": 0})
    assert r.status_code == 200, r.text
    cfg = internal.get(f"{BOT}/{acc}/config", headers=auth(tok)).json()
    assert cfg["version"] != first["version"]
    ch_export = owner.get("/api/channels/export").json()
    money_export = owner.get("/api/money/export").json()
    po = next(x for x in ch_export["po_demo"] if x["account_id"] == acc)
    mx = next(x for x in money_export["accounts"] if x["account_id"] == acc)
    assert cfg["channels"] == po["channels"] == {"1940077808": "Magic Trader", "1385109737": "PocketSignals"}
    assert cfg["money"] == {"version": mx["version"], "values": mx["values"]}
    assert rules.to_po_config(cfg["money"]["values"]) == mx["po_config"]
    assert cfg["account"] == {"id": acc, "kind": "demo", "enabled": True, "label": "Demo"}
    assert cfg["controls"] == {"version": 0, "new_ladders": "allowed", "stop_after_current": False,
                               "halt_clear": None}
    rc = bot_dashboard.parse_config(cfg, acc)
    assert (rc.version, rc.money["base_stake"], rc.money_version) == (cfg["version"], 2.0, 1)
    again = internal.get(f"{BOT}/{acc}/config", headers=auth(tok))
    assert again.json()["version"] == cfg["version"]
    r = internal.get(f"{BOT}/{acc}/config", headers={**auth(tok), "If-None-Match": f'"{cfg["version"]}"'})
    assert r.status_code == 304 and r.content == b""

    assert owner.post(f"/api/live/accounts/{acc}/control", json={"action": "pause"}).status_code == 200
    cfg = internal.get(f"{BOT}/{acc}/config", headers=auth(tok)).json()
    assert cfg["controls"]["new_ladders"] == "paused" and cfg["controls"]["version"] == 1
    assert bot_dashboard.parse_config(cfg, acc).controls.new_ladders_paused is True
    step_up(owner, osec, clock)
    assert owner.post(f"/api/live/accounts/{acc}/control", json={"action": "clear_halt"}).status_code == 200
    cfg = internal.get(f"{BOT}/{acc}/config", headers=auth(tok)).json()
    hc = cfg["controls"]["halt_clear"]
    assert hc["step_up_confirmed"] is True and hc["requested_at"] == app_clock.now().timestamp()
    ctl = bot_dashboard.parse_config(cfg, acc).controls
    assert ctl.halt_clear_confirmed is True and ctl.new_ladders_paused is True


def test_clear_halt_without_a_step_up_time_is_not_confirmed(auth_app, people, internal):
    oid, _, _ = people["owner"]
    acc = account(auth_app, oid)
    tok = issue(auth_app, acc)
    with auth_app.state.sessionmaker() as db:
        db.add(BotControl(account_id=acc, version=1, action="clear_halt", halt_clear_requested_at=app_clock.now(),
                          created_at=app_clock.now()))
        db.commit()
    cfg = internal.get(f"{BOT}/{acc}/config", headers=auth(tok)).json()
    assert cfg["controls"]["halt_clear"]["step_up_confirmed"] is False


def test_real_account_payload_is_refused_by_the_bot(auth_app, people, internal):
    oid, _, _ = people["owner"]
    real = account(auth_app, oid, "Real", kind="real")
    with auth_app.state.sessionmaker() as db:
        db.add(BotToken(account_id=real, token_hash=hashlib.sha256(b"bsb_real").hexdigest(),
                        created_at=app_clock.now()))
        db.commit()
    cfg = internal.get(f"{BOT}/{real}/config", headers=auth("bsb_real")).json()
    assert cfg["account"]["kind"] == "real"
    with pytest.raises(bot_dashboard.RealAccountRefused):
        bot_dashboard.parse_config(cfg, real)


def test_status_ingest_applied_at_and_live_bot_link(auth_app, people, internal, clock):
    oid, _, owner = people["owner"]
    acc = account(auth_app, oid)
    tok = issue(auth_app, acc)
    assert owner.get("/api/live/accounts").json()[0]["bot"] is None
    assert owner.post(f"/api/live/accounts/{acc}/control", json={"action": "pause"}).status_code == 200
    cfg = internal.get(f"{BOT}/{acc}/config", headers=auth(tok)).json()
    r = internal.post(f"{BOT}/{acc}/status", headers=auth(tok),
                      json=status_body(applied_version=cfg["version"], applied_control_version=1, state="paused"))
    assert r.status_code == 200 and r.json()["latest_version"] == cfg["version"]
    with auth_app.state.sessionmaker() as db:
        assert db.scalar(select(BotControl.applied_at).where(BotControl.account_id == acc)) == app_clock.now()
    link = owner.get("/api/live/accounts").json()[0]["bot"]
    assert (link["connected"], link["demo_verified"], link["balance"], link["state"], link["in_sync"],
            link["version_warning"], link["heartbeat_stale"]) == (True, True, 9876.5, "paused", True, False, False)
    hist = owner.get(f"/api/live/accounts/{acc}/history").json()
    assert hist[0]["applied_at"] is not None

    # a newer save the bot has not applied yet: no warning for 2 minutes, then a warning
    r = owner.put(f"/api/money/{acc}", json={"values": {**rules.defaults(), "base_stake": 3.0},
                                             "expected_version": 0})
    assert r.status_code == 200
    link = owner.get("/api/live/accounts").json()[0]["bot"]
    assert (link["in_sync"], link["version_warning"], link["latest_money_version"]) == (False, False, 1)
    clock.advance(seconds=100)
    internal.post(f"{BOT}/{acc}/status", headers=auth(tok),
                  json=status_body(applied_version=cfg["version"], applied_control_version=1, state="paused"))
    clock.advance(seconds=30)
    link = owner.get("/api/live/accounts").json()[0]["bot"]
    assert link["version_warning"] is True and link["heartbeat_stale"] is False
    latest = internal.get(f"{BOT}/{acc}/config", headers=auth(tok)).json()["version"]
    internal.post(f"{BOT}/{acc}/status", headers=auth(tok), json=status_body(applied_version=latest))
    link = owner.get("/api/live/accounts").json()[0]["bot"]
    assert (link["in_sync"], link["mismatch_since"], link["version_warning"]) == (True, None, False)
    clock.advance(minutes=3)
    assert owner.get("/api/live/accounts").json()[0]["bot"]["heartbeat_stale"] is True


def test_status_body_is_validated_without_echo(auth_app, people, internal):
    oid, _, _ = people["owner"]
    acc = account(auth_app, oid)
    tok = issue(auth_app, acc)
    for bad in (status_body(state="exploded"), status_body(source="x"), status_body(applied_version="NOT-HEX"),
                status_body(note="n" * 301), {"connected": True}):
        r = internal.post(f"{BOT}/{acc}/status", headers=auth(tok), json=bad)
        assert r.status_code == 422
        assert "exploded" not in r.text and "NOT-HEX" not in r.text
    r = internal.post(f"{BOT}/{acc}/status", headers=auth(tok), json={**status_body(), "future_field": 1})
    assert r.status_code == 200


def test_deleting_an_account_drops_its_token_and_status(auth_app, people, internal):
    oid, _, _ = people["owner"]
    acc = account(auth_app, oid)
    tok = issue(auth_app, acc)
    assert internal.post(f"{BOT}/{acc}/status", headers=auth(tok), json=status_body()).status_code == 200
    with auth_app.state.sessionmaker() as db:
        db.execute(text("DELETE FROM po_accounts WHERE id = :a"), {"a": acc})
        db.commit()
        assert db.execute(text("SELECT count(*) FROM bot_tokens")).scalar() == 0
        assert db.execute(text("SELECT count(*) FROM bot_status")).scalar() == 0
