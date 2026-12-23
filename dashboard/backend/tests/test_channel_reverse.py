"""Per-account channel Reverse on the throwaway Postgres: owner only, step-up 2FA both ways, demo accounts only,
only on a channel the account trades, audited; the bot payload carries `reversed_channels` only while one is on
(every other account's config version is unchanged) and the bot's own parser accepts it; REAL accounts get none."""
import pytest
import test_channels
from sqlalchemy import text
from test_channels import API, account, audit_rows, ready_channel, step_up

from app.botapi.payload import build_config
from app.models import AccountChannel, PoAccount
from po_demo import dashboard as bot_dashboard

people = test_channels.people   # fixture shared with the channel tests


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


def test_owner_switches_reverse_with_step_up_and_it_is_audited(auth_app, people, clock):
    owner, osec, alice, cid, acc = _setup(auth_app, people)
    before = _config(auth_app, acc)
    assert "reversed_channels" not in before
    r = alice.put(f"{API}/{cid}/accounts/{acc}/reverse", json={"enabled": True})
    assert r.status_code == 403 and r.json()["code"] == "forbidden"
    clock.advance(minutes=20)   # the sign-in 2FA is no longer recent
    r = owner.put(f"{API}/{cid}/accounts/{acc}/reverse", json={"enabled": True})
    assert r.status_code == 403 and r.json()["code"] == "step_up_required"
    step_up(owner, osec, clock)
    r = owner.put(f"{API}/{cid}/accounts/{acc}/reverse", json={"enabled": True})
    assert r.status_code == 200, r.text
    assert r.json()["channel_ids"] == [cid] and r.json()["reversed_channel_ids"] == [cid]
    # the account's user sees it (read only) on the trading list
    mine = alice.get(f"{API}/trading").json()["accounts"]
    assert [a["reversed_channel_ids"] for a in mine] == [[cid]]
    cfg = _config(auth_app, acc)
    assert cfg["reversed_channels"] == ["2074799242"] and cfg["version"] != before["version"]
    assert bot_dashboard.parse_config(cfg, acc).reversed_channels == frozenset({"2074799242"})
    # the same state again changes nothing and needs no step-up
    clock.advance(minutes=20)
    assert owner.put(f"{API}/{cid}/accounts/{acc}/reverse", json={"enabled": True}).status_code == 200
    r = owner.put(f"{API}/{cid}/accounts/{acc}/reverse", json={"enabled": False})
    assert r.status_code == 403 and r.json()["code"] == "step_up_required"
    step_up(owner, osec, clock)
    r = owner.put(f"{API}/{cid}/accounts/{acc}/reverse", json={"enabled": False})
    assert r.status_code == 200 and r.json()["reversed_channel_ids"] == []
    assert _config(auth_app, acc)["version"] == before["version"]
    rows = [(a, d["account"], d["channel"]) for a, _, d in audit_rows(auth_app, "channel_reverse%")]
    assert rows == [("channel_reverse_on", acc, cid), ("channel_reverse_off", acc, cid)]
    assert all(u == people["owner"][0] for _, u, _ in audit_rows(auth_app, "channel_reverse%"))


def test_reverse_needs_a_traded_channel_on_a_demo_account(auth_app, people, clock):
    owner, osec, alice, cid, acc = _setup(auth_app, people)
    aid = people["alice"][0]
    other = account(auth_app, aid, "Second demo")
    r = owner.put(f"{API}/{cid}/accounts/{other}/reverse", json={"enabled": True})
    assert r.status_code == 409 and r.json()["code"] == "not_trading"
    for kind in ("real", "tournament"):
        a = account(auth_app, aid, kind, kind=kind)
        with auth_app.state.sessionmaker() as db:
            db.add(AccountChannel(account_id=a, channel_id=cid))
            db.commit()
        r = owner.put(f"{API}/{cid}/accounts/{a}/reverse", json={"enabled": True})
        assert r.status_code == 409 and r.json()["code"] == "demo_only"
    assert owner.put(f"{API}/{cid}/accounts/9999/reverse", json={"enabled": True}).status_code == 404
    assert owner.put(f"{API}/9999/accounts/{acc}/reverse", json={"enabled": True}).status_code == 404
    assert audit_rows(auth_app, "channel_reverse%") == []


def test_trading_off_drops_reverse_and_on_again_starts_as_posted(auth_app, people, clock):
    owner, osec, alice, cid, acc = _setup(auth_app, people)
    assert owner.put(f"{API}/{cid}/accounts/{acc}/reverse", json={"enabled": True}).status_code == 200
    assert alice.put(f"{API}/{cid}/accounts/{acc}", json={"enabled": False}).json()["reversed_channel_ids"] == []
    assert audit_rows(auth_app, "channel_trading_off")[0][2]["reverse_was_on"] is True
    r = alice.put(f"{API}/{cid}/accounts/{acc}", json={"enabled": True})
    assert r.json()["channel_ids"] == [cid] and r.json()["reversed_channel_ids"] == []
    assert "reversed_channels" not in _config(auth_app, acc)


def test_real_account_payload_carries_reverse_only_once_opted_in_and_demo_bot_refuses_it(auth_app, people):
    oid = people["owner"][0]
    cid = ready_channel(people["owner"][2])
    real = account(auth_app, oid, "Real", kind="real")
    with auth_app.state.sessionmaker() as db:   # even a row set behind the API's back
        db.add(AccountChannel(account_id=real, channel_id=cid, reverse=True))
        db.commit()
    cfg = _config(auth_app, real)
    assert "reversed_channels" not in cfg
    with pytest.raises(bot_dashboard.RealAccountRefused):
        bot_dashboard.parse_config(cfg, real)


def test_export_config_json_lists_reversed_channels(auth_app, people):
    owner, osec, alice, cid, acc = _setup(auth_app, people)
    assert owner.put(f"{API}/{cid}/accounts/{acc}/reverse", json={"enabled": True}).status_code == 200
    po = {p["account_id"]: p for p in owner.get(f"{API}/export").json()["po_demo"]}
    assert '"reversed_channels": [\n    "2074799242"\n  ]' in po[acc]["config_json"]
    with auth_app.state.sessionmaker() as db:
        assert db.execute(text("SELECT reverse FROM po_account_channels")).scalars().all() == [True]
