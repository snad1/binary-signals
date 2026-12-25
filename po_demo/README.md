# po_demo: Pocket Option DEMO signal-mirror bot

Trades the recorder's channel signals on Snad's Pocket Option **demo** account to measure, with
broker-settled demo trades, whether a 5-minute Martingale on those signals makes or loses money.
Demo only, enforced in code (see "Demo lock").

## What it does
- Polls the recorder DB `/opt/binary-signals/data/signals.db` read-only (`file:...?mode=ro` URI) every 5 s
  for new signals from the configured chats (default, all five):
  Evelyn TYL Private (-1003669697680), Magic Trader (-1001940077808), Evelyn Smart Trades (-1003180705668),
  Lorenzo Free (-1002074799242) and PocketSignals (1385109737, Pocket Option's signal bot, a user id).
  The first start only sets a watermark at the newest signal; history is never traded.
- Maps recorder assets to Pocket Option codes: `source='otc'` -> `EURUSD_otc`, otherwise `EURUSD`. A code
  only counts if it is in the live `updateAssets` list; else the signal is `no_equivalent`.
- The same trade posted by two chats (same code, direction and channel entry time) is traded once and
  credited to both chats in the per-channel stats (status `shared`).
- Ladder: $1 base stake, 300 s expiry, Martingale up to level 7 (8 orders). Stake at level k recovers all
  earlier losses at the live payout of the asset: at 85% the ladder is
  1, 2.18, 4.74, 10.31, 22.44, 48.84, 106.30, 231.35 (full loss $427.16). The payout is re-read before every
  level, so the stakes follow it (92%: full loss $330; 80%: $525; 70%: $846).
  A win ends the ladder; a tie repeats the same level once (a second tie ends it as `aborted`).
- Entry limits (Snad, 2026-11-30), both settings: a new ladder starts only if the asset pays at least
  `min_entry_payout_pct` (default 80%, else `low_payout`) and a full loss at that payout would cost at most
  `max_ladder_cost` (default $500, else `too_costly`; with the defaults this means about 82% or more).
  A ladder already running holds when the payout is under `hold_below_pct` (70%, Snad 2026-12-01): it keeps its
  losses, re-checks on every 5-minute mark and carries on at the same level once the payout is back at 70% or
  more (stake sized from that payout, so a win still recovers every loss). After `hold_max_s` (24 h) it gives up.
- Exposure cap: a new ladder is refused (`capped`) when the open stake across running ladders plus the
  new $1 would exceed $500 (`exposure_cap`). Before every order the last demo balance must cover the stake.

## Timing rule (Snad)
- Sources with no entry time (PocketSignals, recorder flags `entry_aligned`, and `entry_aligned_5min` on M5 cards):
  the first order goes on the **next UTC mark of the ladder's expiry strictly after the bot sees the signal**, a mark
  being a time whose seconds since UTC midnight are a multiple of the expiry (`mg.expiry_boundary`). 5 min: seen
  09:16 or 09:19 -> 09:20, exactly 09:10:00 -> 09:15, 09:14:59.9 -> 09:20 (less than 1 s left to send). 1 min: the
  next minute. 2 min: even minutes (09:38 -> 09:40). 3 min: 09:00, 09:03, 09:06 ... 15 min: :00/:15/:30/:45. 1 h: the
  next full hour. An expiry that does not divide a day (7 min) restarts its marks at 00:00 UTC. UTC has no DST.
- Sources that state an entry time: the first order goes at **that time** if it is still ahead (at least 1 s);
  a call posted at or after its own entry time (Evelyn often posts calls late, with the result) is skipped as
  `late` (Snad, 2026-11-30).
- Each later level (or tie repeat) goes in straight away once the previous result is known: L0 09:20:00,
  L1 about 09:25:01, L2 about 09:30:02. `mg_entries` are stored, not used.
One helper does this: `mg.expiry_boundary(t, expiry)`; later levels use the same expiry.

## Expiry per ladder
Precedence (dashboard money key `expiry_mode`):
1. `signal` (dashboard default): the signal's own expiry (`Expiration: M1/M2/M3/M5/M15/M30/H1/S30`, or a channel's
   expiry field); when the post states none, the recorder already filled in the channel's default expiry
   (`expiry_defaulted`, shown as "channel default"); the Money page expiry only when the signal row carries none.
2. `fixed` (override, and file mode always): every ladder uses the money `expiry_s` (file mode: 300 s, unchanged).
Pocket Option takes 5 s to 4 h; a signal outside that is skipped as `bad_expiry`. Each ladder stores `expiry_s` and
`expiry_source` (signal, channel, money); older rows have NULL = 300 s. The 70% hold re-checks the payout on every
mark of the ladder's own expiry, and expected close / close timeout use it too.

## Ladder controls from the Live page (dashboard mode)
The config carries `ladder_controls` (version + `{ladder_id, action}` items, `cancel` or `stop_after_level`). The bot
checks them only where no order is open, so an order in flight always runs to expiry and is settled:
- `cancel` on a scheduled ladder: ends it at once (a waiting ladder is woken), no order, status `cancelled_by_user`.
- `cancel` on a holding ladder (or between levels): ends it with its losses, status `stopped_by_user`, slot freed.
- `stop_after_level`: the order in flight runs to expiry; a win ends the ladder `won`, a loss or tie ends it
  `stopped_by_user` with no next level. On a scheduled ladder level 0 is placed, then the same rule.
- `continue` (dashboard) removes the item, so the ladder carries on.
The bot reports `applied_ladder_control_version`. Both user statuses count as "stopped early" in the report and
Analytics (by reason), never as full losses.

**No early close.** Pocket Option offers no message to close or sell an open option for money back: the bot's
protocol (`protocol.py`) and the public libraries ChipaDevTeam/BinaryOptionsTools-v2 (commit 300569e: only
`openOrder`, `openPendingOrder`, `cancelPendingOrder`, `successcloseOrder` as the expiry result; `sell()` there means a
PUT) and ChipaDevTeam/PocketOptionAPI (commit 9cbdd1e: `openOrder` only) have none. `cancelPendingOrder` cancels a
pending (not yet opened) order, which this bot never uses. So an open order can only run to expiry.

## Settings from the dashboard (Epic 8 phase A)
`config.json` key `settings_source`: `"file"` (default) or `"dashboard"`. In file mode nothing changes: the bot reads
`config.json` exactly as before and never contacts the dashboard. Base stake ($1), expiry (300 s), Martingale depth
(7) and the payout floor (60%) are `Settings` fields whose defaults are those values; `config.json` still cannot set
them (a test checks the defaults and that a live-like `config.json` loads exactly as before).

Dashboard mode (`"settings_source": "dashboard", "dashboard_account_id": N`, optional `"dashboard_url"`, default
`http://127.0.0.1:9502`; plain http only to loopback):
- The token is read from `secrets/dashboard_token` (written by Snad from the dashboard CLI, mode 400, never logged)
  and sent only as a bearer header, without proxies or redirects.
- Every 30 s the bot pulls its config (`dashboard.py`): the channels it trades, the money settings (base stake,
  expiry, levels, floor, minimum entry payout, hold payout and time, caps) and the controls, with a version/ETag.
  The payload is checked as a whole (`dashboard.parse_config`, money values with `money_rules.validate`, the same
  rules the dashboard saves with); anything invalid or partial is refused and the last good config stays. A REAL
  account is refused. Other keys (`signals_db`, `min_running_payout_pct`) still come from `config.json`.
- The last good config is cached in `data/dashboard_config.json` (temp file, fsync, rename). Dashboard unreachable:
  the cache; no cache: `config.json`, exactly as in file mode.
- New settings apply to ladders that start after them: each ladder binds the settings in force when it reaches its
  entry time and keeps them to the end (expiry, stakes, levels, hold rule). A scheduled ladder that reaches its entry while
  paused ends as `paused` without an order; a signal that arrives while paused is recorded as `paused`.
- Pause: no new ladders, running ones finish. Stop after current: pause, and once no ladder runs the bot closes its
  Pocket Option socket and idles (the process stays up, signals are still read and recorded as `paused`); resume
  reconnects (demo proof again). An account switched off in the dashboard counts as paused.
- HALT: in dashboard mode a HALT does not end the process. The bot closes the socket and waits; it removes `data/HALT`
  only when the file records its cause (`<epoch> <reason>` lines, as the guard writes them) AND the dashboard has a
  clear request confirmed with 2FA that was made after that cause. Then the full preflight and the demo proof run
  again. The demo lock is unchanged; a HALT file without a recorded cause is left for Snad.
- Status to the dashboard every 30 s and on every change: heartbeat, connected, demo verified, balance, applied
  config/money/control version, state, settings source, HALT reason, ladders running and scheduled, a note.
- `python -m po_demo.bot check` in dashboard mode also pulls the config once and prints its version and counts.
- Reverse (the dashboard's per-channel switch, or `config.json` `"reversed_channels": [<chat id>, ...]` in file
  mode): a reversed channel's signal is traded in the opposite direction. The ladder row keeps the traded direction
  in `direction` (every level, reconcile and the tournament dry run use it), the posted one in `signal_direction` and
  `reversed = 1`; `signals_seen` gets `traded_direction` and `reversed`. The switch is read only when a signal becomes
  a ladder, so turning it on or off never changes a running ladder. The same-trade check (one ladder per asset and
  direction) uses the traded direction. Older databases get the columns on open (`reversed` 0). Deploy this bot
  version before switching Reverse on in the dashboard: an older bot ignores the key and trades as posted.
- Instant entry (the dashboard's per-channel switch, or `config.json` `"instant_channels": [<chat id>, ...]`): the
  first order of a ladder from that channel goes in as soon as the bot sees the signal (its recorder poll, every
  `poll_s` 5 s), not at the next mark or the stated time; the expiry stays the signal's, counted from the placement.
  Every entry check still runs (payout floor, asset open, balance, exposure, controls, same-trade check) and later
  Martingale levels, Reverse and the 22:00 UTC rollover retry are unchanged. A call seen after its stated time is
  traded at once too, but not one seen a whole expiry or more after its entry time (the recorder's mark for a timeless
  source): that keeps the normal rule (late, or the next mark). Ladders store `instant`, `scheduled_entry_utc` (what
  the normal rule gave), `placed_utc`, `seen_to_place_s` and `schedule_to_place_s` (both measured when the first
  order is sent, for every ladder); `signals_seen` gets `instant`. Deploy this bot before switching it on: an older
  bot ignores the key and waits for the entry time.

## One worker per account (Epic 8 phase B)
`config.json`: `"settings_source": "dashboard", "bot_mode": "supervisor"` (default `"bot_mode": "single"`: exactly
the phase A bot above). The supervisor (`supervisor.py`) reads `secrets/supervisor_token` (written by Snad from the
dashboard CLI `supervisor-token`, mode 400, never logged) and every `supervisor_poll_s` lists the accounts on the bot
API:
- One worker per switched-on DEMO account with a session: an asyncio task running the dashboard-mode bot with its own
  worker token (held in memory), Pocket Option socket, database, HALT file and config cache. The legacy account
  (`legacy_account_id`, default 1) keeps `data/` (its rows get `account_id` 1 at start, idempotent); others use
  `data/accounts/<id>/`. A database recorded for another account is refused (`ForeignDatabase`).
- Sessions: the legacy account reads `secrets/ssid` with `"session_source": "file"` (default), or the dashboard with
  `"dashboard"`; every other account fetches its frame from `GET /internal/bot/accounts/{id}/session` with its worker
  token. The frame stays in memory: never written, never logged (exceptions are logged by type and code line only).
- Refused and not started: REAL accounts (and the full demo lock still runs per worker), accounts without a session,
  and a second account on a session fingerprint already in use (a running worker keeps it, otherwise the lowest id).
- Switched off, deleted, or a new session: the worker drains (no new ladders, running ladders finish) and ends; a new
  session starts a new worker afterwards. A crash restarts after a back-off of 5 s doubling to 5 min; a worker
  refused for its session waits until the session changes. A dashboard that cannot be reached changes nothing.
- Daily loss stop and daily profit target (Money settings, off by default): realised P&L of ladders that finished
  today (UTC). Once hit, no new ladders until the next UTC day; running ladders finish. Reported to the Live page as
  `daily_pnl` and `daily_stop`. Only supervisor workers enforce them.
- Signal dedupe is per account: the same signal is traded by every account that copies its channel, each in its
  own ladder.
- `python -m po_demo.bot check` in supervisor mode lists the accounts and what the supervisor would do with each.

## Demo lock (`guard.py`, no config switch)
- Start is refused (exit 3) if `data/HALT` exists, the secret frame is not `42["auth",{...,"isDemo":1,...}]`
  with a session, or an endpoint is not `wss://` on `demo-api-eu.po.market` / `try-demo-eu.po.market`.
- After every (re)connect no order is possible until `successauth` AND a `successupdateBalance` with
  `isDemo: 1` arrived on that connection.
- Any incoming payload with `isDemo` other than 1 (balance, order replies, deal lists, nested), or any
  balance event without `isDemo: 1`, writes `data/HALT`, stops the bot and it stays stopped
  (systemd `RestartPreventExitStatus=3`) until Snad deletes the file by hand (dashboard mode: see above).
- Send side: every outgoing `openOrder` frame is parsed and must carry `isDemo` exactly 1, checked right
  before `ws.send`; otherwise HALT.
- TLS is verified (`websockets` defaults). The vendored ChipaDevTeam library disables verification, so
  none of its connection code is used; only its message formats were copied.
- The auth frame and session are never logged.

## Protocol notes
Verified live with a connect-only probe: engine.io open `0{sid}`, client `40`, server `40{sid}`, auth frame,
ping `2` / pong `3`, binary events `451-[name,{_placeholder}]` + one JSON binary frame, `updateAssets`,
`successauth`, `updateOpenedDeals`, `successupdateBalance {balance, isDemo}`.
Taken from the library, **not verified live** (first demo trade will tell):
- order: `42["openOrder",{"asset","amount","action":"call|put","isDemo":1,"requestId","optionType":100,"time":300}]`
- open reply `successopenOrder` with `id` (deal id) and `requestId` (fallback match on asset + amount),
  `failopenOrder` on refusal, optional `percentProfit`.
- close `successcloseOrder` as `{profit, deals:[{id, openPrice, closePrice, profit, ...}]}`; a list of
  deals or a single deal is also accepted; `updateClosedDeals` is used if the server sends it.
- result = closePrice vs openPrice in the order's direction (equal = tie); without prices: profit > 0 win,
  else loss (library rule). The first closed deal's key names are logged once to confirm this.
- asset rows: index 1 symbol, 5 payout %, 9 is_otc, 14 tradable.

## Restart safety
Each order row is written (`sending`) before the frame is sent; `UNIQUE(ladder_id, level, attempt)` makes a
second placement of a level impossible. An order whose open reply never came is left `unconfirmed` and
never resent. On start, `reconcile()` settles unsettled orders from the server's opened/closed deal lists
(or waits for their close), then ends the ladder: `won` if its last order won, else `interrupted`.
Ladders are never continued after a restart. Scheduled ladders whose entry is still ahead are re-armed,
past ones become `missed_restart`.

## Files
- `bot.py` service entry (`python -m po_demo.bot run`, `check` = offline preflight), `client.py` socket.io
  client, `guard.py` demo lock, `protocol.py` framing + message formats, `mg.py` ladder math, boundary rule,
  Wilson CI, `mapping.py`, `signals.py` (recorder, read-only), `store.py` (own DB), `report.py`,
  `dashboard.py` (dashboard mode: pull, validate, cache, status, HALT clearing rules), `money_rules.py` (money
  settings rules shared with the dashboard).
- `data/po_demo.db`: `signals_seen`, `ladders` (signal, channel, asset, direction, channel vs aligned entry,
  status, final level, P&L), `orders` (level, attempt, stake, payout, open/close times, result, P&L, deal id).
- `config.example.json` -> `/opt/po-demo/config.json` (optional): `channels`, `exposure_cap`, `min_entry_payout_pct`, `max_ladder_cost`, `signals_db`, `reversed_channels`, `instant_channels`.
  Env overrides: `PO_DEMO_ROOT`, `PO_DEMO_CONFIG`, `PO_DEMO_SIGNALS_DB`, `PO_DEMO_EXPOSURE_CAP`.
- `report.py`: per channel and overall: ladders, wins at each level, full losses, first-entry (L0) win rate
  with 95% Wilson CI vs break-even at the observed payout, net P&L, max drawdown, peak money at risk,
  counts (signals, no_equivalent, capped, aborted, interrupted, closed), entry offset vs channel time.
  `python -m po_demo.report --compact` (under 1,500 chars) was the bot's part of the retired 07:00 report; the
  dashboard's Analytics page reuses `report.py` (its wrapper `daily_section.sh` is in `archive/daily-report/`).
- `po-demo.service`: User=po-demo, CPUQuota=20%, MemoryMax=256M, ProtectSystem=strict, writes only `data/`.

## First install (done 2026-11-30; kept for reference)
1. `useradd --system --home /opt/po-demo --shell /usr/sbin/nologin po-demo`
2. Copy this directory to `/opt/po-demo/po_demo`, `python3 -m venv /opt/po-demo/venv`,
   `/opt/po-demo/venv/bin/pip install -r /opt/po-demo/po_demo/requirements.txt` (Python 3.11+).
3. `mkdir /opt/po-demo/data && chown po-demo: /opt/po-demo/data`;
   `chown po-demo: /opt/po-demo/secrets/ssid && chmod 400 /opt/po-demo/secrets/ssid`.
4. The recorder DB is WAL mode: po-demo needs read access to `signals.db`, `-wal` and `-shm` (they are 0644
   today) and they must exist (the recorder keeps them while it runs).
5. `sudo -u po-demo /opt/po-demo/venv/bin/python -m po_demo.bot check`, then install the unit.

## Deploying a code change
Use `deploy/po_demo_deploy.sh` from a checkout on the server (`--dry-run` first). It backs up code, config and the
databases, waits until no ladder is scheduled or running (a ladder holding for a low payout can block it for up to
`hold_max_s`, 24 h; it says so and gives up after `--max-wait`), rsyncs this directory without `tests` and caches,
restarts the unit and waits for "demo verified" in the journal. A restart mid-ladder would end that ladder as
`interrupted` with its losses. Full runbook, switching modes and rollback: `docs/OPERATIONS.md`.

## Tests (Mac)
```
cd po_demo && python3 -m venv .venv && . .venv/bin/activate && pip install -r requirements-dev.txt
python -m pytest -q tests
```
All tests use a fake socket.io server and a fake clock in temp dirs; no network.
