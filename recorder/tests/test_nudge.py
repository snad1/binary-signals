from bs import nudge

H = 3600


def test_quiet_for_an_hour_nudges():
    assert nudge.due(10 * H, last_signal_utc=9 * H, last_sent_utc=None)


def test_recent_signal_no_nudge():
    assert not nudge.due(10 * H, last_signal_utc=10 * H - 59 * 60, last_sent_utc=None)


def test_not_more_than_once_per_gap():
    assert not nudge.due(10 * H, last_signal_utc=5 * H, last_sent_utc=10 * H - 30 * 60)
    assert nudge.due(10 * H, last_signal_utc=5 * H, last_sent_utc=9 * H)


def test_never_seen_a_signal_nudges():
    assert nudge.due(10 * H, last_signal_utc=None, last_sent_utc=None)


def test_config_carries_nudge_only_for_pocketsignals():
    import os

    from bs.store import channels, load_config
    cfg = load_config(os.path.join(os.path.dirname(__file__), "..", "config.yaml"))
    by = {c["label"]: c.get("nudge") for c in channels(cfg)}
    assert by["PocketSignals"]["command"] == "/start"
    assert all(v is None for k, v in by.items() if k != "PocketSignals")
