"""Per-account channel Instant entry on the throwaway Postgres, with the same rules as Reverse: owner only, step-up
2FA both ways, demo accounts (and REAL ones while opted in), only on a channel the account trades, audited; the bot
payload carries `instant_channels` only while one is on and the bot's own parser accepts it."""
import test_channels
from sqlalchemy import text
from test_channels import API, account, audit_rows, ready_channel, step_up

from app.botapi.payload import build_config
from app.models import AccountChannel, PoAccount, RealTrading
from po_demo import dashboard as bot_dashboard

people = test_channels.people


def _config(app, acc):
    with app.state.sessionmaker() as db:
        return build_config(db, db.get(PoAccount, acc))


def _setup(auth_app, people):
    oid, osec, owner = people["owner"]
    aid, asec, alice = people["alice"]
    cid = ready_channel(owner)
    acc = account(auth_app, aid, "Alice demo")
    assert alice.put(f"{API}/{cid}/accounts/{acc}", json={"enabled": True}).status_code == 200
    return owner, osec, alice, cid, acc


def test_owner_switches_instant_with_step_up_and_it_is_audited(auth_app, people, clock):
    owner, osec, alice, cid, acc = _setup(auth_app, people)
    before = _config(auth_app, acc)
    assert "instant_channels" not in before
    r = alice.put(f"{API}/{cid}/accounts/{acc}/instant", json={"enabled": True})
    assert r.status_code == 403 and r.json()["code"] == "forbidden"
    clock.advance(minutes=20)
    r = owner.put(f"{API}/{cid}/accounts/{acc}/instant", json={"enabled": True})
    assert r.status_code == 403 and r.json()["code"] == "step_up_required"
    step_up(owner, osec, clock)
    r = owner.put(f"{API}/{cid}/accounts/{acc}/instant", json={"enabled": True})
    assert r.status_code == 200, r.text
    assert r.json()["instant_channel_ids"] == [cid] and r.json()["reversed_channel_ids"] == []
    mine = alice.get(f"{API}/trading").json()["accounts"]
    assert [a["instant_channel_ids"] for a in mine] == [[cid]]
    cfg = _config(auth_app, acc)
    assert cfg["instant_channels"] == ["2074799242"] and cfg["version"] != before["version"]
    rc = bot_dashboard.parse_config(cfg, acc)
    assert rc.instant_channels == frozenset({"2074799242"}) and rc.reversed_channels == frozenset()
    clock.advance(minutes=20)
    assert owner.put(f"{API}/{cid}/accounts/{acc}/instant", json={"enabled": True}).status_code == 200
    r = owner.put(f"{API}/{cid}/accounts/{acc}/instant", json={"enabled": False})
    assert r.status_code == 403 and r.json()["code"] == "step_up_required"
    step_up(owner, osec, clock)
    r = owner.put(f"{API}/{cid}/accounts/{acc}/instant", json={"enabled": False})
    assert r.status_code == 200 and r.json()["instant_channel_ids"] == []
    assert _config(auth_app, acc)["version"] == before["version"]
    rows = [(a, u, d["account"], d["channel"]) for a, u, d in audit_rows(auth_app, "channel_instant%")]
    assert rows == [("channel_instant_on", people["owner"][0], acc, cid),
                    ("channel_instant_off", people["owner"][0], acc, cid)]


def test_instant_and_reverse_are_independent(auth_app, people, clock):
    owner, osec, alice, cid, acc = _setup(auth_app, people)
    assert owner.put(f"{API}/{cid}/accounts/{acc}/instant", json={"enabled": True}).status_code == 200
    r = owner.put(f"{API}/{cid}/accounts/{acc}/reverse", json={"enabled": True})
    assert (r.json()["instant_channel_ids"], r.json()["reversed_channel_ids"]) == ([cid], [cid])
    cfg = _config(auth_app, acc)
    assert cfg["instant_channels"] == cfg["reversed_channels"] == ["2074799242"]


def test_instant_needs_a_traded_channel_on_a_demo_or_opted_in_real_account(auth_app, people, clock):
    owner, osec, alice, cid, acc = _setup(auth_app, people)
    aid = people["alice"][0]
    other = account(auth_app, aid, "Second demo")
    r = owner.put(f"{API}/{cid}/accounts/{other}/instant", json={"enabled": True})
    assert r.status_code == 409 and r.json()["code"] == "not_trading"
    for kind in ("real", "tournament"):
        a = account(auth_app, aid, kind, kind=kind)
        with auth_app.state.sessionmaker() as db:
            db.add(AccountChannel(account_id=a, channel_id=cid))
            db.commit()
        r = owner.put(f"{API}/{cid}/accounts/{a}/instant", json={"enabled": True})
        assert r.status_code == 409 and r.json()["code"] == "demo_only"
        assert "Instant entry" in r.json()["detail"]
        if kind == "real":
            real = a
    assert owner.put(f"{API}/{cid}/accounts/9999/instant", json={"enabled": True}).status_code == 404
    assert audit_rows(auth_app, "channel_instant%") == []
    with auth_app.state.sessionmaker() as db:   # the owner opts the REAL account in: the switch is allowed
        db.add(RealTrading(account_id=real, enabled=True))
        db.commit()
    r = owner.put(f"{API}/{cid}/accounts/{real}/instant", json={"enabled": True})
    assert r.status_code == 200 and r.json()["instant_channel_ids"] == [cid]
    cfg = _config(auth_app, real)
    assert cfg["instant_channels"] == ["2074799242"]
    assert bot_dashboard.parse_real_config(cfg, real).instant_channels == frozenset({"2074799242"})


def test_trading_off_drops_instant_and_on_again_starts_scheduled(auth_app, people, clock):
    owner, osec, alice, cid, acc = _setup(auth_app, people)
    assert owner.put(f"{API}/{cid}/accounts/{acc}/instant", json={"enabled": True}).status_code == 200
    assert alice.put(f"{API}/{cid}/accounts/{acc}", json={"enabled": False}).json()["instant_channel_ids"] == []
    assert audit_rows(auth_app, "channel_trading_off")[0][2]["instant_was_on"] is True
    r = alice.put(f"{API}/{cid}/accounts/{acc}", json={"enabled": True})
    assert r.json()["channel_ids"] == [cid] and r.json()["instant_channel_ids"] == []
    assert "instant_channels" not in _config(auth_app, acc)


def test_export_config_json_lists_instant_channels(auth_app, people):
    owner, osec, alice, cid, acc = _setup(auth_app, people)
    assert owner.put(f"{API}/{cid}/accounts/{acc}/instant", json={"enabled": True}).status_code == 200
    po = {p["account_id"]: p for p in owner.get(f"{API}/export").json()["po_demo"]}
    assert '"instant_channels": [\n    "2074799242"\n  ]' in po[acc]["config_json"]
    with auth_app.state.sessionmaker() as db:
        assert db.execute(text("SELECT instant FROM po_account_channels")).scalars().all() == [True]
