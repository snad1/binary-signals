# Tournament mode

Goal: copy the same binary signals into a FREE Pocket Option tournament (for example "Daily Free": 12 h, starting
balance T100, re-buy $1, verified clients only, prize pool for the top 3), next to the demo bot, which keeps
running unchanged.

The big risk: a tournament is traded with the REAL (verified) Pocket Option session, not the demo one. One wrong
field in an order could place a real-money trade. This build is therefore split in two:

- **Dry run (what runs in this build).** No session, no Pocket Option socket, no code path that sends anything to
  Pocket Option. It replays the ladders a DEMO worker really traded with the tournament's own money settings, and
  records what the tournament would have traded, in T units.
- **Live parts (built, tested against a fake server only, locked).** Client, guard and bot for real tournament
  orders. They cannot run until the tournament protocol is confirmed by a capture (section 3) and written into the
  code in a reviewed PR.

## 1. Phase 1: what public code says about tournaments

Sources read (read-only clones, no install, nothing run):

| Repo | Commit | Date |
|---|---|---|
| ChipaDevTeam/BinaryOptionsTools-v2 | 300569e50ece8cae1b88a5525e9268263141446f | 2026-11-29 |
| ChipaDevTeam/BinaryOptionsToolsV1 | 728cb31e71c572eea6eadb2c83fcb3d34a9de3c4 | 2026-11-23 |
| ChipaDevTeam/PocketOptionAPI | 9cbdd1e8b0e2bee9131872454a291070e7bfa7bd | 2026-04-26 |
| theshadow76/PocketOptionAPI | 9cbdd1e8b0e2bee9131872454a291070e7bfa7bd (same tree as ChipaDevTeam) | 2026-04-26 |
| lordralinc/pocket_option | 799ae3845a8afa0c82a0b1f63eba29ad9ff4c062 | 2026-08-09 |
| chema-creator/PocketOptionApi | 5b7418a51f577732a4e7f7aeeecf969610bda3cb | 2026-04-17 |
| A11ksa/API-Pocket-Option | 93188c339a4db589c1105a1ed60398312b5437b6 | 2025-09-08 |
| usmanch96/pypocketoption | ce13aea381bf78209dc89fc05f63ed08f0afdeb5 | 2026-07-14 |
| ALSHAWAFI/pocket-option-api | db1b94a15575e547a7653aca5b5d472d1ace4731 | 2026-09-21 |
| theshadow76/RussBot | b5bdbc295e2813c63b28f785dcd2b0a656552ddb | 2025-09-09 |
| Lu-Yi-Hsun/pocketoptionapi_async | not readable: GitHub asked for a login (private, renamed or removed) | - |

### Known (with sources)

- **Auth frame.** `42["auth",{"session":...,"isDemo":0|1,"uid":...,"platform":...}]`; the real account sends
  `isDemo` with the session (lordralinc `reverse/emit_events.md` lines 95-121; ChipaDevTeam/PocketOptionAPI
  `pocketoptionapi_async/client.py` line 691 builds `"isDemo": 1 if self.is_demo else 0`). Snad's DevTools capture
  shows the same shape.
- **Balance message.** `successupdateBalance` carries `{isDemo, balance}` and nothing else that the libraries model
  (lordralinc `pocket_option/models.py` lines 787-803, `SuccessUpdateBalanceEvent`: `is_demo` alias `isDemo`,
  `balance`; BinaryOptionsTools-v2 `crates/binary_options_tools/src/pocketoption/modules/balance.rs` lines 20-26
  reads only `balance` and keeps the rest as unknown extras; ChipaDevTeam/PocketOptionAPI
  `pocketoptionapi_async/websocket_client.py` line 675).
- **Order frame.** `openOrder` = `{asset, amount, action, isDemo, requestId, optionType: 100, time}`
  (lordralinc `reverse/emit_events.md` lines 123-138; BinaryOptionsTools-v2
  `crates/binary_options_tools/src/pocketoption/types.rs` lines 733-742 `struct OpenOrder` and line 830 example
  `42["openOrder",{"asset":"EURUSD_otc","amount":1.0,"action":"call","isDemo":1,...,"optionType":100,"time":60}]`).
  The only account selector any library sends is `isDemo`.
- **Order confirmation.** `successopenOrder` / `failopenOrder`, closed deals via `successcloseOrder` /
  `updateClosedDeals` (lordralinc `reverse/on_events.md` lines 332-365). lordralinc documents the
  `successopenOrder` payload as `{}` (line 338), i.e. not reverse-engineered.
- **Tournaments exist as a feature flag only, and on another broker.** The only "tournament" hit in all the code is
  ExpertOption (not Pocket Option): BinaryOptionsTools-v2 `crates/binary_options_tools/src/expertoptions/modules/
  profile.rs` line 362 sends `supportedFeatures: [..., "tournaments", ...]`. The other hit
  (ALSHAWAFI `pocket_trader/indicators.py`) is a genetic-algorithm "tournament selection", unrelated.

### Unknown (no public source at all)

1. How the socket shows that the **tournament** balance is the active one: does `successupdateBalance` carry a
   tournament field (for example a tournament id), or is it `isDemo: 0` with the T balance, or another event?
2. How an `openOrder` **targets the tournament balance** instead of the real one (a field like `tournamentId`,
   `isTournament`, another `optionType`, or a separate socket/endpoint).
3. How the server **confirms which balance an order used** (fields in `successopenOrder` and in the closed deal).
4. **Joining**, the **tournament list** and the **rank** messages (and whether the trading socket host differs).
5. The **re-buy** message (we only need to know it so the guard can be sure it is never sent; the bot has no re-buy
   code at all).

Until 1-3 are known, live tournament trading is impossible to do safely. **This build runs the dry run only.**

## 2. What is built

### Account kind `tournament` (dashboard)

- Owner only; the owner's own account (not for other users). Adding one and switching it on need step-up 2FA and
  the account name typed again, like REAL accounts. Changing the tournament or its money settings needs step-up too.
- Holds **no session and no socket URLs**: the dashboard refuses them, and the bot API never hands a session out for
  it (`/session` refuses non-demo accounts; the tournament worker gets its own token from
  `/internal/bot/supervisor/accounts/{id}/tournament-token`, never a session).
- Per account: tournament name, optional tournament id, start balance (default T100), max stake per order.
- Money settings start from `TOURNAMENT_DEFAULTS` (po_demo/money_rules.py): base T1, Martingale up to MG4
  (at 85 %: 1, 2.18, 4.74, 10.31, 22.44; a full loss costs T40.67), full-ladder-cost cap T45. Extra rules: the cost
  cap must stay on and fit the start balance, and the base stake must fit the max stake.
- **Max stake per order**: default T25, hard ceiling T25 (code constant `TOURNAMENT_STAKE_HARD_MAX`); po_demo's
  `config.json` `tournament_stake_ceiling` can only lower it. A T1 max would stop every ladder at its first order
  (MG1 at T1 base is T2.18), so the default is the ceiling and the risk is bounded by the cost cap.
- Migration **0012**: `po_accounts.kind` gains `tournament` (column 8 -> 16 chars), new table
  `tournament_settings`, and `bot_status.mode` / `bot_status.tournament_guard`. Downgrade refuses while a
  tournament account exists.
- **Live** shows the account with a TOURNAMENT tag, DRY RUN tag, T units, and a red tag when the guard tripped.
  Ladder controls are refused for it (they belong to the demo account it replays).
- **Analytics** for a tournament account is in T units with a dry-run note; the all-accounts total leaves
  tournament accounts out (dollars and T units are never added together).
- **Alerts**: new rule "Tournament guard tripped" (on by default for tournament accounts only); the
  "disconnected" rule is skipped for a dry run (it has no socket by design).

### Worker (po_demo, supervisor mode)

- Global kill switch `tournament_enabled` in `/opt/po-demo/config.json`, **false by default**. Only JSON `true`
  switches it on; while off the supervisor starts no tournament worker of any kind.
- A tournament account gets its own worker class, its own data dir `data/accounts/<id>/`, the same signal channels
  as configured in the dashboard, and its own HALT file.
- The dry run follows one DEMO account's database (config `tournament_shadow_account_id`, 0 = the legacy demo
  account). For every ladder the demo worker traded, it computes the tournament ladder with the tournament money
  settings against the tournament balance (same payouts and broker-settled results), and records ladders and
  orders with order status `dry` and notes starting `dry:`. Stops (cost cap, daily stops, the balance running
  out) apply as in the real bot. It never opens a socket.
- The demo workers are unchanged: `parse_config` now refuses any account that is not `demo`, so a demo worker can
  never run a tournament or real account, and the demo lock (auth says demo, server confirms demo balance, every
  order `isDemo: 1`, HALT on any real sign) is untouched.

### Live parts (locked; for later)

`po_demo/tournament.py`: `TournamentClient`, `TournamentGuard`, `TournamentBot`. `VERIFIED_PROTOCOL = None` and
`TOURNAMENT_HOSTS` is empty, so a live client cannot connect and any order is refused with a HALT. Guards, each
with tests against a fake tournament server that speaks a **hypothetical** protocol:

1. Orders leave only through `place_tournament_order`, which adds the tournament targeting fields; the generic
   `place_order` HALTs on a tournament client.
2. Before each order, the last balance message from the server must be the tournament balance, else HALT.
3. Every order confirmation and closed deal must carry the tournament markers; a confirmation on the real balance
   HALTs that worker for good and the dashboard raises "Tournament guard tripped" (Telegram, via the alert engine).
4. Stake hard ceiling: a stake above the max never leaves the process (the ladder stops before it, the send check
   HALTs as a backstop).
5. Kill switch (above). 6. Demo lock unchanged (above).
7. Outgoing events are an allowlist (`ps`, `auth`, `openOrder`); no re-buy, join or switch-balance message exists in
   the client, and a test scans the package source to prove it.

## 3. Capture Snad should do (fills the unknowns)

Do this on the Mac, in a browser where Pocket Option is logged in, during a free tournament you have joined.
Never share the `auth` or `user_init` lines or any line holding `session`, `uid` or a token.

1. Open the tournament in the trading screen, then DevTools (Cmd+Opt+I) > Network > filter **WS**, click the
   `socket.io` connection, open **Messages**. Clear the list (the circle-slash icon).
2. In the message filter box, enable regex and paste:
   `successupdateBalance|updateBalance|openOrder|successopenOrder|failopenOrder|successcloseOrder|updateClosedDeals|tournament|Tournament`
3. Switch the account selector to the tournament balance (if it was already on it, switch to demo and back).
   Screenshot the `successupdateBalance` lines that appear (both directions). These answer unknown 1.
4. Place **one T1 trade** (minimum, 1 minute). Screenshot:
   - the outgoing (green arrow) `openOrder` line: answers unknown 2;
   - the incoming `successopenOrder` line: answers unknown 3;
   - when it closes, the `successcloseOrder` / `updateClosedDeals` line: confirms 3.
5. Clear the filter, change it to `tournament|Tournament|rank|leader`, open the tournament list / leaderboard
   panel, and screenshot what appears (answers 4). Do not press re-buy; if a re-buy dialog is open, close it.
6. Before sending, check every screenshot: no `auth`, `user_init`, `session`, `uid`, email or token visible. Blur
   anything that is.

With these, a follow-up PR fills `VERIFIED_PROTOCOL` and `TOURNAMENT_HOSTS`, updates the fake server to the real
shapes, and adds the live-mode supervisor path (still behind `tournament_enabled` plus a separate live flag).

## 4. Deploy plan (not done in this PR)

1. Merge after review. Back up the dashboard DB (`pg_dump`), deploy the dashboard (migration 0012 runs on start).
   Existing accounts and bots are unaffected: demo rows keep `kind = demo`, `bot_status.mode` stays NULL.
2. Deploy po-demo with `deploy/po_demo_deploy.sh`. `tournament_enabled` stays absent/false: nothing changes in the
   running bot.
3. In the dashboard, add a tournament account (owner, 2FA, typed name), set the money settings, switch it on.
4. When ready for the dry run, set `"tournament_enabled": true` (and optionally `tournament_shadow_account_id`) in
   `/opt/po-demo/config.json` and restart po-demo. The Live page shows the dry-run worker; Analytics shows T P&L.
5. Rollback: set `tournament_enabled` false (or switch the account off) and restart po-demo; for the dashboard,
   delete tournament accounts, then `alembic downgrade 0011`.
