# binary-signals: Telegram signal recorder + PAPER ledger

Measures the real win rate of Snad's binary-options signal channels (4, see Channels). **PAPER ONLY.**

## Hard rules (for whoever operates this, incl. the server Hermes `ops`)
- No real money. No orders on any broker (Pocket Option, Quotex, IQ Option... have no official API;
  automating them breaks their terms). The "demo account" is our own SQLite paper ledger.
- The MT5 terminal (`mt5-ic-terminal`, prefix `/root/.mt5-icmarkets`, DISPLAY :101) is shared by two live
  bots. This service only READS rates/ticks through `mt5_fetch.py` (one short Wine call per check batch,
  under a file lock, `nice 10`). Never trade, never restart that terminal from here.
- Never ask for / handle Snad's Telegram code, password or 2FA. He runs `login.sh` himself.
  Never print `secrets/telegram.json` or `secrets/*.session` (both 0600, dir 0700).
- Don't touch smc-bot, crypto-ic-bot, crypto-paper, mt5-ic-terminal, hermes-gateway, Coolify, wolfbet-*.

## Channels (multi-channel since 2026-11-28)
One Telethon client reads every channel in `config.yaml` → `channels:` (one NewMessage + one MessageEdited
handler with `chats=[...]`). Every message/signal row carries `chat_id` (bare channel id); result posts attach
**only to signals of the same channel**. Per channel: `label`, `tz` (when a signal has no timezone),
`expiry_s`, `max_mg` (the channel's own Martingale levels), `unmarked_otc` (`never|weekend|always`: how to
treat pairs written without "OTC"), optional `templates`. Without `channels:` the old `telegram.channel`
+ `parser.default_tz` are used. `reader.py` writes the list to table `channels` (read by deriv-demo).

## Channels from the dashboard (Epic 9)
`config.yaml` key `channels_source`: `file` (default) or `dashboard`. In file mode nothing changes: the list above is
read at start and the dashboard is never contacted (tested: same chats filter, an unknown id still stops the start).

Dashboard mode (`bs/dashboard.py`, `bs/live_channels.py`):
- Every 60 s (`dashboard.poll_s`) the recorder pulls `GET /internal/recorder/channels` from the dashboard's loopback
  bot API (`dashboard.url`, default `http://127.0.0.1:9502`; plain http only to loopback, no proxies, no redirects)
  with the recorder token from `dashboard.token_file` (default `/opt/binary-signals/secrets/recorder_token`, written by
  Snad from the dashboard CLI `recorder-token`, never logged). ETag: an unchanged list costs a 304.
- The entries are the Channels export's `recorder_yaml` entries (same function in the dashboard; a test checks them
  equal) and go through the same `store.channels()` and parser as file mode, so parsing does not change. Onboarding
  channels are recorded (never traded); archived ones are not read (their rows stay).
- Only a complete, valid list is used (ids, labels, fixed-offset timezones, expiry, MG levels, OTC rule, templates
  that compile, nudge command and times; an empty list is refused); otherwise the list in use stays.
- Start: the dashboard's list, else the last good one cached in `data/dashboard_channels.json` (temp file, fsync,
  rename), else `config.yaml` channels exactly as in file mode. Events: `service_start` carries `channels_source`
  (`dashboard`, `cache`, `file`) and `channels_version`; every change emits `channels_update` (added, removed,
  changed).
- Changes apply **without a restart and without reconnecting Telegram**: the handlers take every chat and store only
  those in the current list; a new channel is resolved read-only (`get_entity`, `get_dialogs` once if needed) and
  recorded from that moment (no backfill); one that cannot be resolved is skipped with a warning and retried on the
  next pull (in file mode it still stops the start). Timezone, templates, nudge and the other settings of a channel
  apply to the next message. A daylight-saving switch of an IANA zone in the dashboard comes through by itself.
- The PocketSignals `/start` nudge follows the list too (still sent from this process only).
- `--only` and `--backfill-days` runs take the list once at start and do not poll. The CLI report scripts
  (`report.py`, `claimed_strategy.py`, `day_loss_check.py`) still label channels from `config.yaml` and the
  `channels` table; the dashboard's Analytics page is the place for per-channel numbers.

Switching (both ways only needs a recorder restart, which never cuts a demo ladder): see `docs/OPERATIONS.md`.

| channel (peer id) | format | tz | expiry | MG | results |
|---|---|---|---|---|---|
| Evelyn TYL Private (-1003669697680) | card `📊 🇺🇸 USD/PKR 🇵🇰 OTC / Expiration 5M / Entry at 01:30 / 🟩 BUY / 1️⃣ level At 01:35..` | UTC-4 | 5m | 3 | `✅WIN⁰/¹/²/³`, losses not posted; many signals re-posted hours late together with their result |
| Magic Trader (-1001940077808) | `GBP/CAD; 01:30; PUT 🟥 / 🕐 TIME TO 01:35 / 1st GALE.. 2nd GALE..`, never writes OTC | UTC-3 | 5m | 2 | `DIRECT WIN ✅`, `WIN WITH GALE ✅` (level not said → `G`), `❌ Folks/Guys...` = loss |
| Evelyn Smart Trades (-1003180705668) | same card as TYL (re-posts private-club signals, mostly late) | UTC-4 | 5m | 3 | `✅WIN⁰..³`, rare `❌ LOSS` |
| Lorenzo Free (-1002074799242) | card like TYL without 📊, 1 free signal per session (~5/day), + a "get ready" reply re-stating it (deduped) | UTC+0 | 5m | 3 | `✅ WIN ✅ - Direct victory.`, `✅ WIN¹..³`, `❌ LOSS ❌`, `⛔️ OPERATION CANCELLED` |
| PocketSignals (bot chat, user 1385109737) | `SIGNAL ⬇ / Asset: YERUSD_otc / Payout: 85% / Accuracy: 86% / Expiration: M5`, no entry time: entry = next 5-minute mark after the post (Snad's rule); config `format: po_signal_bot`, `incoming_only: true` (Snad's own /start and settings messages in the chat are skipped) | UTC+0 | 5m | 0 | none posted (outcomes only from the demo bot or prices) |

Parser rules added for these: report posts (`REPORT`) are summaries, never signals; result posts must be
short (≤ 60 chars); a same-channel signal re-stated (same asset/direction/entry) is stored once; a result
posted together with a signal whose bare time resolved to the future shifts that signal back 24 h
(`day_shifted_by_result`); a result appended to the signal post by an edit is attached to it.
Magic Trader pairs on weekdays are treated as real market (checked against MT5): an assumption.
Real samples: `tests/real_samples.json` (copied read-only), tests in `tests/test_channels.py`.
After a parser/config change: stop the service, back up the DB, `venv/bin/python reparse.py --yes`
(rebuilds signals from raw messages; new signal ids → bump deriv-demo `meta.last_signal_id` while it is stopped).

## Layout
```
config.yaml          channel, parser templates/timezones, price sources, ledger params
secrets/             telegram.json {api_id, api_hash} + binary_signals.session   (0600)
login.sh / login.py  one-time interactive login (Snad)
reader.py            the service: Telethon reader (new + edited msgs) + checker loop every 120 s
bs/parser.py         signal/result parser (raw text always stored; unparsed are logged, kind='unparsed')
bs/prices.py         Binance aggTrades/klines + MT5 ticks/M1 with no-lookahead audit
mt5_fetch.py         READ-ONLY Wine-Python helper (copy_ticks_range / copy_rates_range)
bs/pipeline.py       ingest + attach channel results + outcome checker
bs/ledger.py         paper ledger (MG variant + no-MG variant), rebuilt from verified trades
report.py            full report     daily_summary.py   short text summary
bs/dashboard.py      dashboard channel source: pull, validate, cache, fallback (channels_source: dashboard)
bs/live_channels.py  the running set of channels, changed without reconnecting
synthetic_test.py    end-to-end test with 300 random signals (own DB data/synthetic.db)
check_mt5_offset.py  verifies MT5 server-time offset vs Binance EURUSDT (expect +2h winter / +3h summer)
data/signals.db, data/events.jsonl, data/service.log
```

## 1. Login (Snad, once)
1. On https://my.telegram.org → log in with your phone → **API development tools** → create an app
   (any name/short name, platform "Other"). Copy **api_id** (number) and **api_hash**.
2. From your own terminal:
   ```
   ssh -t personal-vps /opt/binary-signals/login.sh --list
   ```
   It asks for api_id, api_hash (hidden), phone (+233...), the login code Telegram sends you, and your 2FA
   password (hidden) if set. Then it lists your channels with ids.
3. Put the channel in `config.yaml` → `telegram.channel:` (`-100...` id for private channels, or `@name`).
   Optionally set `parser.default_tz` to the channel's timezone if its posts carry no timezone
   (many binary channels use UTC-3), and look at the first real messages to add a template if needed.

## 2. Start
```
cd /opt/binary-signals
venv/bin/python reader.py --backfill-days 14      # optional: import last 14 days, check, exit
systemctl enable --now binary-signals              # live recording
systemctl status binary-signals; tail -f data/service.log
```
The session can be revoked any time in Telegram → Settings → Devices ("binary-signals-recorder").

## 3. Reports
```
venv/bin/python report.py --days 14               # per channel: per-day + to-date + claimed block
venv/bin/python report.py --channel magic          # one channel (id or part of label); --all = combined
venv/bin/python claimed_strategy.py --days 14      # per-channel claimed stats (--compact, --channel)
venv/bin/python day_loss_check.py --channel lorenzo  # 'after first loss' check per channel (--yesterday)
venv/bin/python report.py --rebuild               # rebuild paper ledger first (after config change)
venv/bin/python daily_summary.py                  # short text summary
venv/bin/python reader.py --check-only            # run outcome checks now
venv/bin/python -m pytest -q tests/               # 82 tests (parser, ledger, channels, nudge, dashboard mode)
venv/bin/python synthetic_test.py                 # end-to-end pipeline test (~3 min, separate DB)
```
**The 07:00 Telegram report is retired** (Snad, 2026-12): the cron line on the server is commented out and the
dashboard's Analytics page shows the same numbers. The shell wrappers (`daily_claims_report.sh` and the bots'
`daily_section.sh`) moved to `archive/daily-report/`, whose README says how to bring the report back. The report code
above stays: the dashboard reuses `bs/claims.py`, `claimed_strategy.py` and `day_loss_check.py`.

## How outcomes are decided
- Entry price = last trade/tick at or before entry time; exit price = last trade/tick at or before
  entry + expiry. CALL wins if exit > entry, PUT if exit < entry, equal = TIE (refund, ends sequence).
- MG step k starts at the time the channel gave (or previous expiry), checked only if the previous step lost.
- **No lookahead:** every request window ends at the decision time; every price is asserted
  `data_ts <= t` (`prices.AUDIT`, `tests/test_lookahead_ledger.py`). Checks run only `settle_delay_s`
  (120 s) after the last possible expiry.
- Precision: Binance aggTrades (ms) → `1s`; MT5 ticks (ms, **bid** by default, `prices.mt5_price: mid`
  to change) → `1s`. If no trade/tick in the lookback, fallback = close of last completed 1-min bar,
  flagged `1m` (low precision). Our feed is not the binary broker's feed: tiny moves (1-2 points) can
  differ from what the broker showed; ties are therefore rare/approximate. MT5 times are server time
  (New York +7h = UTC+2/+3), converted automatically; `check_mt5_offset.py` verifies it.
- **OTC pairs** ("EUR/USD OTC", weekends) are broker-generated prices → `unverifiable`, counted
  separately, excluded from win rate. Assets with no source → `unsupported` (same). FX signals with
  no data (market closed) → `no_data`.
- Channel result posts ("WIN ✅", "MG1 win", "LOSS ❌", "DOJI") attach to the replied-to signal, else the
  latest unresolved signal (same asset if named) within 2 h. `mismatch=1` when the claim differs from
  the verified result (also wrong MG step). Edited messages are stored as new revisions (original kept).
- Signals posted after their entry time get flag `posted_after_entry` (a red flag for a channel).

## Paper ledger
$1,000 start, fixed stake 1 % of start ($10), payout 85 %. MG variant: up to `mg_max_steps` (1)
following the channel's MG steps, stake sized to recover the sequence's losses + base profit
($21.76 at 85 %), daily stop after 1 fully lost sequence. No-MG variant: first entry only, $10.
Break-even per-trade win rate = 1/(1+payout) = 54.1 %; Martingale does not change it.
Verdict needs ≥ 100 verifiable signals; uses Wilson 95 % interval vs break-even.

## Troubleshooting
- `mt5_error` in events.jsonl → terminal busy/down; signals stay `pending` and retry next round.
  Do NOT restart mt5-ic-terminal for this service; tell Snad.
- Session expired / revoked → service exits "Session not authorized" → Snad reruns `login.sh`.
- Unparsed messages: `sqlite3 data/signals.db "select msg_id,note,text from messages where kind='unparsed'"`
  → add a template to `config.yaml parser.templates` and a test.
