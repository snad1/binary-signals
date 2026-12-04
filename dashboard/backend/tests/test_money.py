"""/api/money on the throwaway Postgres: defaults, preview from po_demo.mg, versioned saves with history and audit,
scoping between users, step-up and typed confirmation on REAL accounts, the import CLI on a COPY of a po-demo
config.json (never the live file) and the export."""
import json

import pytest
from sqlalchemy import select, text

from app import cli
from app import clock as app_clock
from app.models import AccountChannel, Channel, MoneySettings, PoAccount
from app.money import rules
from app.money.seed import import_money_settings
from app.settings import get_settings
from authkit import code, make_user, sign_in
from po_demo import mg
from po_demo.config import Settings as BotSettings

API = "/api/money"
LIVE_CONFIG = {"channels": {"1940077808": "Magic Trader"}, "min_entry_payout_pct": 70, "max_ladder_cost": 100000,
               "exposure_cap": 100000}


@pytest.fixture
def people(auth_app, clock):
    oid, osec = make_user(auth_app, "owner@x.io", role="owner")
    aid, asec = make_user(auth_app, "alice@x.io")
    bid, bsec = make_user(auth_app, "bob@x.io")
    return {
        "owner": (oid, osec, sign_in(auth_app, clock, "owner@x.io", osec)),
        "alice": (aid, asec, sign_in(auth_app, clock, "alice@x.io", asec)),
        "bob": (bid, bsec, sign_in(auth_app, clock, "bob@x.io", bsec)),
    }


def account(app, user_id, label="Demo", kind="demo", balance=None):
    with app.state.sessionmaker() as db:
        a = PoAccount(user_id=user_id, label=label, kind=kind, endpoints={"urls": []}, created_at=app_clock.now())
        if balance is not None:
            a.last_test_at, a.last_test_ok, a.last_test_balance = app_clock.now(), True, balance
        db.add(a)
        db.commit()
        return a.id


def vals(**over):
    return {**rules.defaults(), **over}


def step_up(c, sec, clock):
    clock.advance(seconds=30)
    assert c.post("/api/auth/step-up", json={"code": code(sec)}).status_code == 200


def stale_2fa(clock):
    """Past the 15-minute step-up window of every signed-in client."""
    clock.advance(minutes=20)


def save(c, acc, values, version, confirm=None):
    body = {"values": values, "expected_version": version}
    if confirm is not None:
        body["confirm"] = confirm
    return c.put(f"{API}/{acc}", json=body)


def audit_rows(app, like="money%"):
    with app.state.sessionmaker() as db:
        return db.execute(text("SELECT action, user_id, detail FROM audit_log WHERE action LIKE :l ORDER BY id"),
                          {"l": like}).all()


def test_new_account_shows_the_live_defaults_and_meta(auth_app, people):
    aid, _, alice = people["alice"]
    acc = account(auth_app, aid, balance=512.5)
    r = alice.get(f"{API}/{acc}")
    assert r.status_code == 200, r.text
    m = r.json()
    assert (m["version"], m["is_default"], m["saved_by"]) == (0, True, None)
    assert m["values"] == rules.defaults()
    assert m["account"]["balance"] == 512.5 and m["account"]["kind"] == "demo"
    meta = alice.get(f"{API}/meta").json()
    assert meta["expiries"] == [60, 120, 180, 300, 600, 900, 1800, 3600]
    assert meta["defaults"]["min_entry_payout_pct"] == 70.0 and meta["slider"] == [50, 95]
    assert alice.get(f"{API}/{acc}/history").json() == []


@pytest.mark.parametrize("payout", [60, 70, 85, 92, 95])
def test_preview_equals_po_demo_mg(auth_app, people, payout):
    aid, _, alice = people["alice"]
    acc = account(auth_app, aid)
    v = vals(base_stake=2, max_level=8)
    r = alice.post(f"{API}/{acc}/preview", json={"values": v, "payout_pct": payout})
    assert r.status_code == 200, r.text
    p = r.json()["preview"]
    assert [row["stake"] for row in p["rows"]] == mg.ladder(2, payout, 8, 60)
    assert p["full_loss_cost"] == mg.ladder_cost(2, payout, 8, 60)
    assert [c["cost"] for c in p["costs"]] == [mg.ladder_cost(2, x, 8, 60) for x in (70, 80, 85, 90, 92)]


def test_preview_reports_errors_diff_and_what_a_save_needs(auth_app, people):
    oid, _, owner = people["owner"]
    demo = account(auth_app, oid, "Demo")
    real = account(auth_app, oid, "Live", kind="real", balance=50.0)
    r = owner.post(f"{API}/{demo}/preview", json={"values": vals(base_stake=0, hold_below_pct=10), "payout_pct": 85})
    body = r.json()
    assert r.status_code == 200 and body["preview"] is None
    assert set(body["errors"]) == {"base_stake", "hold_below_pct"}
    body = owner.post(f"{API}/{demo}/preview", json={"values": vals(max_level=8), "payout_pct": 85}).json()
    assert [d["key"] for d in body["diff"]] == ["max_level"] and body["risk_raising"] == ["max_level"]
    assert (body["needs_step_up"], body["needs_confirm"]) == (False, False)
    body = owner.post(f"{API}/{real}/preview", json={"values": vals(max_level=8), "payout_pct": 85}).json()
    assert (body["needs_step_up"], body["needs_confirm"]) == (True, True)
    assert body["preview"]["balance"] == 50.0 and body["preview"]["balance_runs_out_at"] == 5
    body = owner.post(f"{API}/{real}/preview", json={"values": vals(max_ladder_cost=500), "payout_pct": 85}).json()
    assert (body["needs_step_up"], body["needs_confirm"]) == (True, False)
    body = owner.post(f"{API}/{real}/preview", json={"values": vals(), "payout_pct": 85}).json()
    assert body["diff"] == [] and body["needs_step_up"] is False
    assert owner.post(f"{API}/{demo}/preview", json={"values": vals(), "payout_pct": 101}).status_code == 422
    assert owner.post(f"{API}/{demo}/preview", json={"values": {**vals(), "junk": 1}, "payout_pct": 85}
                      ).status_code == 422


def test_demo_save_needs_no_step_up_and_is_versioned_with_history_and_audit(auth_app, people, clock):
    aid, _, alice = people["alice"]
    acc = account(auth_app, aid)
    stale_2fa(clock)
    r = save(alice, acc, vals(base_stake=2, max_ladder_cost=800), 0)
    assert r.status_code == 200, r.text
    m = r.json()
    assert (m["version"], m["is_default"], m["saved_by"], m["source"]) == (1, False, "alice@x.io", "dashboard")
    assert m["values"]["base_stake"] == 2.0 and m["values"]["max_ladder_cost"] == 800.0
    r = save(alice, acc, vals(base_stake=2, max_ladder_cost=800, expiry_s=60), 1)
    assert r.json()["version"] == 2
    # the same values again: no new version, no audit row
    assert save(alice, acc, vals(base_stake=2, max_ladder_cost=800, expiry_s=60), 2).json()["version"] == 2
    hist = alice.get(f"{API}/{acc}/history").json()
    assert [(h["version"], h["changed"], h["created_by"]) for h in hist] == [
        (2, ["expiry_s"], "alice@x.io"), (1, ["base_stake", "max_ladder_cost"], "alice@x.io")]
    assert hist[1]["values"] == rules.normalize(vals(base_stake=2, max_ladder_cost=800))
    rows = audit_rows(auth_app)
    assert [(a, u) for a, u, _ in rows] == [("money_settings_saved", aid)] * 2
    d = rows[0][2]
    assert (d["account"], d["kind"], d["version"], d["changed"]) == (acc, "demo", 1, ["base_stake", "max_ladder_cost"])
    assert d["before"] == {"base_stake": 1.0, "max_ladder_cost": None}
    assert d["after"] == {"base_stake": 2.0, "max_ladder_cost": 800.0}
    assert d["risk_raising"] == ["base_stake"]


def test_save_rejects_invalid_and_stale(auth_app, people):
    aid, _, alice = people["alice"]
    acc = account(auth_app, aid)
    r = save(alice, acc, vals(min_entry_payout_pct=50, max_level=12), 0)
    assert r.status_code == 400 and r.json()["code"] == "invalid_settings"
    assert "Martingale levels:" in r.json()["detail"] and "under the hard payout floor" in r.json()["detail"]
    assert save(alice, acc, vals(base_stake=3), 0).status_code == 200
    r = save(alice, acc, vals(base_stake=4), 0)
    assert r.status_code == 409 and r.json()["code"] == "stale"
    with auth_app.state.sessionmaker() as db:
        assert db.scalar(select(MoneySettings.version).order_by(MoneySettings.version.desc())) == 1


def test_scoping_between_users(auth_app, people):
    aid, _, alice = people["alice"]
    _, _, bob = people["bob"]
    _, _, owner = people["owner"]
    acc = account(auth_app, aid)
    for r in (bob.get(f"{API}/{acc}"), bob.get(f"{API}/{acc}/history"),
              bob.post(f"{API}/{acc}/preview", json={"values": vals(), "payout_pct": 85}),
              save(bob, acc, vals(base_stake=5), 0)):
        assert r.status_code == 404 and r.json()["code"] == "not_found"
    assert owner.get(f"{API}/{acc}").status_code == 200
    r = save(owner, acc, vals(base_stake=5), 0)
    assert r.status_code == 200 and r.json()["saved_by"] == "owner@x.io"
    assert bob.get(f"{API}/export").json() == {"accounts": []}
    assert [a["account_id"] for a in alice.get(f"{API}/export").json()["accounts"]] == [acc]
    assert people["alice"][2].get(f"{API}/meta").status_code == 200


def test_real_account_needs_step_up_and_typed_label_for_risk(auth_app, people, clock):
    oid, osec, owner = people["owner"]
    real = account(auth_app, oid, "Live money", kind="real")
    stale_2fa(clock)
    r = save(owner, real, vals(max_ladder_cost=500), 0)
    assert r.status_code == 403 and r.json()["code"] == "step_up_required"
    step_up(owner, osec, clock)
    # a cap switched on lowers risk: step-up is enough
    r = save(owner, real, vals(max_ladder_cost=500), 0)
    assert r.status_code == 200 and r.json()["version"] == 1
    for confirm in (None, "live money", "Live"):
        r = save(owner, real, vals(max_ladder_cost=500, max_level=8), 1, confirm)
        assert r.status_code == 400 and r.json()["code"] == "confirmation_mismatch"
    r = save(owner, real, vals(max_ladder_cost=500, max_level=8), 1, " Live money ")
    assert r.status_code == 200 and r.json()["version"] == 2
    # switching the cap off raises risk too
    r = save(owner, real, vals(max_level=8), 2)
    assert r.status_code == 400 and r.json()["code"] == "confirmation_mismatch"
    stale_2fa(clock)
    r = save(owner, real, vals(max_level=8), 2, "Live money")
    assert r.status_code == 403 and r.json()["code"] == "step_up_required"
    rows = audit_rows(auth_app)
    assert [r[2]["version"] for r in rows] == [1, 2]
    assert rows[1][2]["risk_raising"] == ["max_level"] and rows[1][2]["kind"] == "real"


def test_demo_risk_raising_change_needs_no_confirmation(auth_app, people, clock):
    aid, _, alice = people["alice"]
    acc = account(auth_app, aid)
    stale_2fa(clock)
    r = save(alice, acc, vals(base_stake=10, max_level=10, min_payout_pct=50, min_entry_payout_pct=50,
                              hold_below_pct=50), 0)
    assert r.status_code == 200, r.text


def test_import_cli_maps_the_live_config_and_is_idempotent(auth_app, auth_db_url, people, tmp_path, capsys,
                                                         monkeypatch):
    oid, _, owner = people["owner"]
    acc = account(auth_app, oid, "Snad demo")
    po = tmp_path / "config.json"
    po.write_text(json.dumps(LIVE_CONFIG))
    monkeypatch.setenv("DATABASE_URL", auth_db_url)
    get_settings.cache_clear()
    try:
        args = ["import-money-settings", "--po-config", str(po), "--account-id", str(acc)]
        assert cli.main(args) == 0
        assert "saved as version 1" in capsys.readouterr().err
        assert cli.main(args) == 0
        assert "nothing written" in capsys.readouterr().err
    finally:
        get_settings.cache_clear()
    m = owner.get(f"{API}/{acc}").json()
    assert (m["version"], m["source"], m["saved_by"]) == (1, "import", None)
    assert m["values"] == {**rules.defaults(), "expiry_mode": "fixed"}   # a file-mode bot runs one fixed expiry
    rows = audit_rows(auth_app)
    assert [(a, u) for a, u, _ in rows] == [("money_settings_imported", oid)]
    assert rows[0][2]["via"] == "cli" and rows[0][2]["account"] == acc


def test_import_changes_make_a_new_version_and_bad_input_writes_nothing(auth_app, people, tmp_path):
    oid, _, owner = people["owner"]
    acc = account(auth_app, oid)
    po = tmp_path / "config.json"
    po.write_text(json.dumps({"min_entry_payout_pct": 85, "max_ladder_cost": 400, "hold_max_s": 3600}))
    with auth_app.state.sessionmaker() as db:
        rep = import_money_settings(db, str(po), acc)
        assert rep.version == 1
        # po_demo's own default exposure cap (500) applies when the file sets none
        po.write_text(json.dumps({"min_entry_payout_pct": 85, "max_ladder_cost": 400, "hold_max_s": 3600,
                                  "exposure_cap": 100000}))
        rep = import_money_settings(db, str(po), acc)
        assert (rep.version, rep.changed) == (2, ["exposure_cap"])
        po.write_text("{not json")
        with pytest.raises(SystemExit):
            import_money_settings(db, str(po), acc)
        po.write_text(json.dumps({"min_entry_payout_pct": 40}))
        with pytest.raises(SystemExit, match="under the hard payout floor"):
            import_money_settings(db, str(po), acc)
        with pytest.raises(SystemExit, match="No PO account"):
            import_money_settings(db, str(po), 9999)
    v = owner.get(f"{API}/{acc}").json()
    assert v["version"] == 2
    assert (v["values"]["min_entry_payout_pct"], v["values"]["max_ladder_cost"], v["values"]["hold_max_h"],
            v["values"]["exposure_cap"]) == (85.0, 400.0, 1.0, None)


def test_export_gives_the_config_json_the_bot_would_read(auth_app, people, clock):
    oid, _, owner = people["owner"]
    aid, _, alice = people["alice"]
    mine = account(auth_app, oid, "Snad demo")
    hers = account(auth_app, aid, "Alice demo")
    with auth_app.state.sessionmaker() as db:
        ch = Channel(peer="-1001940077808", chat_id="1940077808", label="Magic Trader", status="recording",
                     created_at=app_clock.now())
        db.add(ch)
        db.flush()
        db.add(AccountChannel(account_id=mine, channel_id=ch.id, created_at=app_clock.now()))
        db.commit()
    assert save(alice, hers, vals(max_ladder_cost=300, daily_loss_stop=50, hold_max_h=2), 0).status_code == 200
    exp = owner.get(f"{API}/export").json()["accounts"]
    by_id = {a["account_id"]: a for a in exp}
    assert set(by_id) == {mine, hers}
    m = by_id[mine]
    cfg = json.loads(m["config_json"])
    assert cfg["channels"] == {"1940077808": "Magic Trader"}
    assert {k: cfg[k] for k in ("min_entry_payout_pct", "max_ladder_cost", "exposure_cap")} == \
        {"min_entry_payout_pct": 70.0, "max_ladder_cost": 100000.0, "exposure_cap": 100000.0}
    # what the live bot would run with that file equals the defaults the dashboard shows
    bot = BotSettings().apply(cfg)
    assert (bot.min_entry_payout_pct, bot.max_ladder_cost, bot.hold_max_s) == (70.0, 100000.0, 86400.0)
    assert set(m["bot_ignores_today"]) == {"base_stake", "expiry_s", "expiry_mode", "max_level", "min_payout_pct"}
    h = by_id[hers]
    assert h["version"] == 1 and h["po_config"]["max_ladder_cost"] == 300.0 and h["po_config"]["hold_max_s"] == 7200
    assert h["dashboard_only"] == {"daily_loss_stop": 50.0, "daily_profit_target": None}
    assert BotSettings().apply(json.loads(h["config_json"])).max_ladder_cost == 300.0
