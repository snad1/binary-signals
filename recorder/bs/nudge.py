"""Keep a bot chat's signals flowing: resend its start command after it has gone quiet.

Snad 2026-12-01: Pocket Option's signal bot seems to stop sending after a while and resumes after /start
(seen 2026-11-30: no signal 23:30-03:31 UTC, then signals again right after his /start). The only message the
recorder ever writes, and only to chats whose config has a `nudge:` block:

    nudge: {command: "/start", quiet_min: 60, min_gap_min: 60}
"""


def due(now, last_signal_utc, last_sent_utc, quiet_min=60, min_gap_min=60):
    """True when the chat has had no signal for quiet_min and we have not nudged within min_gap_min."""
    if last_sent_utc is not None and now - last_sent_utc < min_gap_min * 60:
        return False
    if last_signal_utc is None:
        return True
    return now - last_signal_utc >= quiet_min * 60


def last_signal_utc(con, chat_id):
    r = con.execute("SELECT MAX(date_utc) FROM messages WHERE chat_id=? AND kind='signal'", (str(chat_id),)).fetchone()
    return r[0] if r and r[0] is not None else None
