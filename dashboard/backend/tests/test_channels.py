"""/api/channels on the throwaway Postgres: owner-only management, onboarding with the recorder's parser on REAL
samples, the ready gate (N parsed samples + step-up), archive/restore/delete rules, nudge settings, per-account
trading switches scoped between users, and the audit trail."""
import json
import os
from datetime import UTC, datetime

import pytest
from sqlalchemy import select, text

from app import clock as app_clock
from app.models import AccountChannel, PoAccount
from authkit import code, make_user, sign_in

API = "/api/channels"
REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
REAL = json.load(open(os.path.join(REPO, "recorder", "tests", "real_samples.json")))["channels"]
MAGIC_TPL = (r"^\s*(?P<asset>[A-Z]{3}/[A-Z]{3}(?:[ -]?OTC)?)\s*;\s*(?P<time>\d{1,2}:\d{2})\s*;\s*"
             r"(?P<direction>CALL|PUT)\b.*$")


def real(peer, mid):
    m = next(m for m in REAL[peer]["messages"] if m["id"] == mid)
    return {"text": m["text"], "posted_at": datetime.fromtimestamp(m["date_utc"], UTC).isoformat()}


def signal_samples():
    """Three REAL signal cards (Lorenzo Free, UTC+0) and one REAL result post."""
    lor = "-1002074799242"
    cards = [m for m in REAL[lor]["messages"] if m["id"] in (140381, 140414, 139193)]
    assert len(cards) == 3
    return [real(lor, m["id"]) for m in cards], real(lor, 140382)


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


def account(app, user_id, label="Demo", kind="demo"):
    with app.state.sessionmaker() as db:
        a = PoAccount(user_id=user_id, label=label, kind=kind, endpoints={"urls": []}, created_at=app_clock.now())
        db.add(a)
        db.commit()
        return a.id


def create(c, link="-1002074799242", label="Lorenzo Free", tz="UTC+0", **extra):
    return c.post(API, json={"link": link, "label": label, "tz": tz, **extra})


def audit_rows(app, like="channel%"):
    with app.state.sessionmaker() as db:
        return db.execute(text("SELECT action, user_id, detail FROM audit_log WHERE action LIKE :l ORDER BY id"),
                          {"l": like}).all()


def ready_channel(owner, **kw):
    """A Lorenzo channel marked ready with three real cards (2FA from sign-in still fresh)."""
    cid = create(owner, **kw).json()["id"]
    cards, _ = signal_samples()
    assert owner.post(f"{API}/{cid}/samples", json={"samples": cards}).status_code == 201
    r = owner.post(f"{API}/{cid}/ready")
    assert r.status_code == 200, r.text
    return cid


def step_up(c, sec, clock):
    clock.advance(seconds=30)
    assert c.post("/api/auth/step-up", json={"code": code(sec)}).status_code == 200


def test_owner_adds_channel_by_link_normalised_and_onboarding(auth_app, people):
    oid, _, owner = people["owner"]
    r = create(owner, link="https://t.me/c/2074799242/140381", tz="utc+0")
    assert r.status_code == 201, r.text
    ch = r.json()
    assert (ch["peer"], ch["chat_id"], ch["tz"], ch["status"]) == ("-1002074799242", "2074799242", "UTC+0",
                                                                    "onboarding")
    assert ch["tradeable"] is False and ch["is_bot_chat"] is False and ch["incoming_only"] is False
    assert (ch["format"], ch["expiry_s"], ch["max_mg"], ch["unmarked_otc"]) == ("generic", 300, 3, "never")
    bot = create(owner, link="1385109737", label="PocketSignals", format="po_signal_bot").json()
    assert bot["is_bot_chat"] and bot["incoming_only"] is True
    rows = audit_rows(auth_app)
    assert [(a, u) for a, u, _ in rows] == [("channel_created", oid), ("channel_created", oid)]
    assert rows[0][2]["chat_id"] == "2074799242"


@pytest.mark.parametrize("body,code_", [
    ({"link": "t.me/+invite"}, "invalid_link"),
    ({"link": "Magic Trader"}, "invalid_link"),
    ({"tz": "New York"}, "invalid_tz"),
    ({"tz": "UTC+15"}, "invalid_tz"),
    ({"format": "custom"}, "invalid_template"),
    ({"format": "custom", "templates": ["(?P<asset>x)"]}, "invalid_template"),
    ({"format": "custom", "templates": ["(broken"]}, "invalid_template"),
])
def test_create_validation(people, body, code_):
    _, _, owner = people["owner"]
    r = create(owner, **body)
    assert r.status_code == 400 and r.json()["code"] == code_, r.text


def test_same_chat_in_another_form_is_a_duplicate(people):
    _, _, owner = people["owner"]
    assert create(owner, link="-1001940077808", label="Magic").status_code == 201
    r = create(owner, link="t.me/c/1940077808", label="Magic again")
    assert r.status_code == 409 and r.json()["code"] == "exists" and "Magic" in r.json()["detail"]


def test_users_see_the_list_but_only_the_owner_manages(auth_app, people):
    _, _, owner = people["owner"]
    _, _, alice = people["alice"]
    cid = create(owner).json()["id"]
    assert [c["id"] for c in alice.get(API).json()] == [cid]
    assert alice.get(f"{API}/meta").json()["min_ready_samples"] == 3
    denied = [alice.post(API, json={"link": "-1001", "label": "x", "tz": "UTC"}),
              alice.patch(f"{API}/{cid}", json={"label": "x"}),
              alice.get(f"{API}/{cid}/samples"),
              alice.post(f"{API}/{cid}/samples", json={"samples": [{"text": "x"}]}),
              alice.post(f"{API}/{cid}/preview", json={"samples": [{"text": "x"}]}),
              alice.post(f"{API}/{cid}/ready"),
              alice.post(f"{API}/{cid}/archive"),
              alice.post(f"{API}/{cid}/restore"),
              alice.delete(f"{API}/{cid}"),
              alice.put(f"{API}/{cid}/nudge", json={"enabled": True}),
              alice.get(f"{API}/export")]
    assert [r.status_code for r in denied] == [403] * len(denied)
    assert {r.json()["code"] for r in denied} == {"forbidden"}
    assert audit_rows(auth_app, "channel_%")[-1][0] == "channel_created"


def test_onboarding_samples_parse_with_the_recorder_parser(auth_app, people):
    _, _, owner = people["owner"]
    cid = create(owner, link="-1001940077808", label="Magic Trader", tz="UTC-3", format="custom",
                 templates=[MAGIC_TPL], max_mg=2, unmarked_otc="weekend").json()["id"]
    card, result = real("-1001940077808", 94834), real("-1001940077808", 94845)
    r = owner.post(f"{API}/{cid}/samples", json={"samples": [card, result, {"text": "Good morning traders"}]})
    assert r.status_code == 201, r.text
    body = r.json()
    assert (body["parsed_ok"], body["needed"], body["can_mark_ready"]) == (1, 3, False)
    first, second, third = body["samples"]
    s = first["parsed"]["signals"][0]
    assert (s["asset"], s["direction"], s["expiry_s"]) == ("GBPCAD", "PUT", 300)
    assert s["entry"] == {"utc": "2026-11-28T04:30:00+00:00", "channel": "2026-11-28T01:30:00-03:00"}
    assert len(s["martingale"]) == 2
    assert second["parsed"]["result"] == {"claim": "WIN", "step": 0, "asset": None}
    assert second["parsed"]["why"] == "A result post, not a signal."
    assert not third["parsed"]["ok"] and third["parsed"]["why"]
    assert any("2 more sample" in b for b in body["blockers"])
    # samples are stored and parsed again with the channel's current settings on every read
    assert owner.get(f"{API}/{cid}/samples").json()["samples"][0]["id"] == first["id"]
    assert owner.get(API).json()[0]["samples"] == 3
    assert audit_rows(auth_app, "channel_samples_added")[0][2]["count"] == 3


def test_preview_tries_unsaved_settings_and_stores_nothing(people):
    _, _, owner = people["owner"]
    cid = create(owner, link="-1001940077808", label="Magic Trader", tz="UTC+0").json()["id"]
    card = real("-1001940077808", 94834)
    plain = owner.post(f"{API}/{cid}/preview", json={"samples": [card]}).json()
    tuned = owner.post(f"{API}/{cid}/preview", json={"samples": [card], "tz": "UTC-3", "format": "custom",
                                                     "templates": [MAGIC_TPL], "max_mg": 2}).json()
    assert tuned["samples"][0]["parsed"]["signals"][0]["entry"]["utc"] == "2026-11-28T04:30:00+00:00"
    assert plain["samples"][0]["parsed"]["signals"][0]["entry"]["utc"] != "2026-11-28T04:30:00+00:00"
    assert tuned["samples"][0]["id"] is None and not tuned["can_mark_ready"]
    assert owner.get(f"{API}/{cid}/samples").json()["samples"] == []
    r = owner.post(f"{API}/{cid}/preview", json={"samples": [card], "tz": "Nowhere/Zone"})
    assert r.status_code == 400 and r.json()["code"] == "invalid_tz"


def test_ready_needs_n_parsed_samples_and_step_up(auth_app, people, clock):
    oid, osec, owner = people["owner"]
    _, _, alice = people["alice"]
    aacc = account(auth_app, people["alice"][0])
    cid = create(owner).json()["id"]
    cards, result = signal_samples()
    owner.post(f"{API}/{cid}/samples", json={"samples": cards[:2] + [result]})
    r = owner.post(f"{API}/{cid}/ready")
    assert r.status_code == 409 and r.json()["code"] == "not_ready" and "1 more sample" in r.json()["detail"]
    # an onboarding channel is never tradeable
    r = alice.put(f"{API}/{cid}/accounts/{aacc}", json={"enabled": True})
    assert r.status_code == 409 and r.json()["code"] == "not_tradeable"
    owner.post(f"{API}/{cid}/samples", json={"samples": cards[2:]})
    clock.advance(minutes=16)
    r = owner.post(f"{API}/{cid}/ready")
    assert r.status_code == 403 and r.json()["code"] == "step_up_required"
    assert owner.get(API).json()[0]["status"] == "onboarding"
    step_up(owner, osec, clock)
    r = owner.post(f"{API}/{cid}/ready")
    assert r.status_code == 200, r.text
    assert (r.json()["status"], r.json()["tradeable"]) == ("recording", True) and r.json()["ready_at"]
    assert audit_rows(auth_app, "channel_ready")[0][1:] == (oid, {"channel": cid, "label": "Lorenzo Free",
                                                                   "chat_id": "2074799242", "parsed_samples": 3})
    r = owner.post(f"{API}/{cid}/ready")
    assert r.status_code == 409 and "Already ready" in r.json()["detail"]


def test_ready_gate_counts_with_current_settings(people):
    """Samples that parse only with the right format stop counting when the format is wrong."""
    _, _, owner = people["owner"]
    cid = create(owner, link="1385109737", label="PocketSignals", format="po_signal_bot", max_mg=0).json()["id"]
    card = {"text": "SIGNAL \u2b07\n\nAsset: YERUSD_otc\nPayout: 85%\nAccuracy: 86%\nExpiration: M5",
            "posted_at": "2026-11-30T09:16:12Z"}
    body = owner.post(f"{API}/{cid}/samples", json={"samples": [card] * 3}).json()
    assert body["parsed_ok"] == 3 and body["can_mark_ready"]
    assert body["samples"][0]["parsed"]["signals"][0]["entry"]["utc"] == "2026-11-30T09:20:00+00:00"
    owner.patch(f"{API}/{cid}", json={"format": "generic"})
    assert owner.get(f"{API}/{cid}/samples").json()["parsed_ok"] == 0


def test_username_channel_needs_numeric_id_before_ready(people):
    _, _, owner = people["owner"]
    ch = create(owner, link="@lorenzo_free_signals").json()
    assert (ch["peer"], ch["chat_id"]) == ("@lorenzo_free_signals", None)
    cards, _ = signal_samples()
    body = owner.post(f"{API}/{ch['id']}/samples", json={"samples": cards}).json()
    assert body["parsed_ok"] == 3 and not body["can_mark_ready"]
    assert any("numeric chat id" in b for b in body["blockers"])
    assert owner.post(f"{API}/{ch['id']}/ready").status_code == 409
    r = owner.patch(f"{API}/{ch['id']}", json={"chat_id": "-1002074799242"})
    assert (r.json()["peer"], r.json()["chat_id"]) == ("-1002074799242", "2074799242")
    assert owner.post(f"{API}/{ch['id']}/ready").status_code == 200
    r = owner.patch(f"{API}/{ch['id']}", json={"chat_id": "-1009999"})
    assert r.status_code == 409 and r.json()["code"] == "not_onboarding"


def test_editing_how_a_ready_channel_parses_needs_step_up(auth_app, people, clock):
    _, osec, owner = people["owner"]
    cid = ready_channel(owner)
    clock.advance(minutes=16)
    assert owner.patch(f"{API}/{cid}", json={"label": "Lorenzo"}).status_code == 200
    r = owner.patch(f"{API}/{cid}", json={"tz": "UTC-3"})
    assert r.status_code == 403 and r.json()["code"] == "step_up_required"
    step_up(owner, osec, clock)
    r = owner.patch(f"{API}/{cid}", json={"tz": "America/Sao_Paulo", "max_mg": 2})
    assert r.status_code == 200 and (r.json()["tz"], r.json()["max_mg"]) == ("America/Sao_Paulo", 2)
    changed = [d["fields"] for a, _, d in audit_rows(auth_app, "channel_updated")]
    assert changed == [["label"], ["tz", "max_mg"]]


def test_trading_toggles_are_scoped_to_the_callers_accounts(auth_app, people, clock):
    _, _, owner = people["owner"]
    aid, asec, alice = people["alice"]
    bid, _, bob = people["bob"]
    a1, real_ = account(auth_app, aid, "Alice demo"), account(auth_app, aid, "Alice real", kind="real")
    b1 = account(auth_app, bid, "Bob demo")
    cid = ready_channel(owner)
    r = alice.put(f"{API}/{cid}/accounts/{a1}", json={"enabled": True})
    assert r.status_code == 200 and r.json()["channel_ids"] == [cid]
    # bob cannot see or switch alice's account
    r = bob.put(f"{API}/{cid}/accounts/{a1}", json={"enabled": False})
    assert r.status_code == 404 and r.json()["code"] == "not_found"
    assert [a["id"] for a in bob.get(f"{API}/trading").json()["accounts"]] == [b1]
    mine = alice.get(f"{API}/trading").json()["accounts"]
    assert {a["id"]: a["channel_ids"] for a in mine} == {a1: [cid], real_: []}
    everyone = owner.get(f"{API}/trading").json()["accounts"]
    assert {a["id"] for a in everyone} == {a1, real_, b1}
    # a REAL account needs step-up to switch a channel on, never to switch it off
    clock.advance(minutes=16)
    r = alice.put(f"{API}/{cid}/accounts/{real_}", json={"enabled": True})
    assert r.status_code == 403 and r.json()["code"] == "step_up_required"
    step_up(alice, asec, clock)
    assert alice.put(f"{API}/{cid}/accounts/{real_}", json={"enabled": True}).status_code == 200
    clock.advance(minutes=16)
    r = alice.put(f"{API}/{cid}/accounts/{real_}", json={"enabled": False})
    assert r.status_code == 200 and r.json()["channel_ids"] == []
    # the owner may switch another user's account (owned() lets the owner see all)
    assert owner.put(f"{API}/{cid}/accounts/{b1}", json={"enabled": True}).json()["channel_ids"] == [cid]
    acts = [(a, d["account"]) for a, _, d in audit_rows(auth_app, "channel_trading_%")]
    assert acts == [("channel_trading_on", a1), ("channel_trading_on", real_), ("channel_trading_off", real_),
                    ("channel_trading_on", b1)]
    assert alice.put(f"{API}/999/accounts/{a1}", json={"enabled": True}).status_code == 404


def test_archived_channels_are_hidden_never_tradeable_and_keep_data(auth_app, people):
    _, _, owner = people["owner"]
    aid, _, alice = people["alice"]
    a1 = account(auth_app, aid)
    cid = ready_channel(owner)
    alice.put(f"{API}/{cid}/accounts/{a1}", json={"enabled": True})
    r = owner.post(f"{API}/{cid}/archive")
    assert r.status_code == 200 and (r.json()["status"], r.json()["tradeable"]) == ("archived", False)
    assert alice.get(API).json() == []
    assert [c["id"] for c in alice.get(API, params={"archived": True}).json()] == [cid]
    assert alice.get(f"{API}/trading").json()["accounts"][0]["channel_ids"] == []
    with auth_app.state.sessionmaker() as db:
        assert db.scalars(select(AccountChannel)).all() == []
    r = alice.put(f"{API}/{cid}/accounts/{a1}", json={"enabled": True})
    assert r.status_code == 409 and "Archived" in r.json()["detail"]
    r = owner.post(f"{API}/{cid}/samples", json={"samples": [{"text": "x"}]})
    assert r.status_code == 409 and r.json()["code"] == "archived"
    assert len(owner.get(f"{API}/{cid}/samples").json()["samples"]) == 3
    assert audit_rows(auth_app, "channel_archived")[0][2]["untoggled_accounts"] == [a1]
    r = owner.post(f"{API}/{cid}/restore")
    assert r.json()["status"] == "recording" and r.json()["archived_at"] is None
    assert alice.get(f"{API}/trading").json()["accounts"][0]["channel_ids"] == []
    onb = create(owner, link="-1001940077808", label="Magic").json()["id"]
    owner.post(f"{API}/{onb}/archive")
    assert owner.post(f"{API}/{onb}/restore").json()["status"] == "onboarding"
    assert [a for a, _, _ in audit_rows(auth_app, "channel_restored")] == ["channel_restored", "channel_restored"]


def test_delete_only_onboarding_without_samples_with_step_up(auth_app, people, clock):
    _, osec, owner = people["owner"]
    ready = ready_channel(owner)
    sampled = create(owner, link="-1001940077808", label="Magic").json()["id"]
    owner.post(f"{API}/{sampled}/samples", json={"samples": [{"text": "x"}]})
    empty = create(owner, link="-1003669697680", label="Evelyn").json()["id"]
    for cid in (ready, sampled):
        r = owner.delete(f"{API}/{cid}")
        assert r.status_code == 409 and r.json()["code"] == "not_deletable"
    clock.advance(minutes=16)
    r = owner.delete(f"{API}/{empty}")
    assert r.status_code == 403 and r.json()["code"] == "step_up_required"
    step_up(owner, osec, clock)
    assert owner.delete(f"{API}/{empty}").json() == {"ok": True}
    assert {c["id"] for c in owner.get(API).json()} == {ready, sampled}
    assert audit_rows(auth_app, "channel_deleted")[0][2]["peer"] == "-1003669697680"


def test_sample_delete_and_limits(auth_app, people):
    _, _, owner = people["owner"]
    cid = create(owner).json()["id"]
    two = owner.post(f"{API}/{cid}/samples", json={"samples": [{"text": "a"}, {"text": "b"}]}).json()
    sid = two["samples"][0]["id"]
    assert len(owner.delete(f"{API}/{cid}/samples/{sid}").json()["samples"]) == 1
    assert owner.delete(f"{API}/{cid}/samples/{sid}").status_code == 404
    assert owner.post(f"{API}/{cid}/samples", json={"samples": [{"text": "x" * 4001}]}).status_code == 422
    assert owner.post(f"{API}/{cid}/samples", json={"samples": [{"text": "x"}] * 21}).status_code == 422
    auth_app.state.settings.channel_max_samples = 3
    r = owner.post(f"{API}/{cid}/samples", json={"samples": [{"text": "x"}] * 3})
    assert r.status_code == 409 and r.json()["code"] == "too_many_samples"


def test_nudge_settings_bot_chats_only(auth_app, people):
    oid, _, owner = people["owner"]
    bot = create(owner, link="1385109737", label="PocketSignals", format="po_signal_bot").json()["id"]
    chan = create(owner).json()["id"]
    body = {"enabled": True, "command": "/start", "quiet_min": 60, "min_gap_min": 60}
    r = owner.put(f"{API}/{bot}/nudge", json=body)
    assert r.status_code == 200 and r.json()["nudge"] == body
    r = owner.put(f"{API}/{chan}/nudge", json=body)
    assert r.status_code == 409 and r.json()["code"] == "not_bot_chat"
    r = owner.put(f"{API}/{bot}/nudge", json={**body, "command": "start"})
    assert r.status_code == 400 and r.json()["code"] == "invalid_command"
    assert owner.put(f"{API}/{bot}/nudge", json={**body, "quiet_min": 2}).status_code == 422
    owner.put(f"{API}/{bot}/nudge", json={**body, "enabled": False, "quiet_min": 90})
    owner.put(f"{API}/{bot}/nudge", json={**body, "enabled": False, "quiet_min": 90})
    rows = audit_rows(auth_app, "channel_nudge_updated")
    assert len(rows) == 2 and rows[1][1] == oid
    assert rows[1][2]["before"] == body and rows[1][2]["after"]["quiet_min"] == 90


def test_export_shows_recorder_yaml_and_po_channels(auth_app, people):
    import yaml
    oid, _, owner = people["owner"]
    acc = account(auth_app, oid, "Snad demo")
    cid = ready_channel(owner)
    create(owner, link="@new_source", label="New one", tz="America/New_York")
    owner.put(f"{API}/{cid}/accounts/{acc}", json={"enabled": True})
    r = owner.get(f"{API}/export")
    assert r.status_code == 200
    out = r.json()
    entries = yaml.safe_load(out["recorder_yaml"])["channels"]
    assert entries[0] == {"id": -1002074799242, "label": "Lorenzo Free", "tz": "UTC+0", "expiry_s": 300,
                          "max_mg": 3, "unmarked_otc": "never"}
    assert entries[1]["id"] == "@new_source" and entries[1]["tz"] in ("UTC-5", "UTC-4")
    assert any("fixed offsets" in w for w in out["warnings"]) and any("no numeric id" in w for w in out["warnings"])
    assert out["po_demo"][0]["channels"] == {"2074799242": "Lorenzo Free"}
    assert json.loads(out["po_demo"][0]["config_json"]) == {"channels": {"2074799242": "Lorenzo Free"}}
