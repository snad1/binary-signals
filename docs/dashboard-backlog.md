# Binary-signals dashboard: backlog

Source: Snad's voice note, 2026-12-02. Status: Epics 1 to 9 built (see "Status" at the end). Each story ships as its
own branch and PR
(x-implement flow), with its own tests run on the server in a scratch copy, never against the live bot.

## Goal
One web dashboard, hosted on the server through Coolify, that runs and configures the Pocket Option bot and the
signal recorder: accounts and sessions, channels, money settings, and reports. Nothing is set by editing files
on the server any more.

## Ground rules (apply to every epic)
- Secrets (PO session frames, Telegram session, 2FA seeds) are stored encrypted in the database, never shown
  again after saving, never logged, never sent to the browser.
- A REAL account can only be added, switched on or have its money settings changed after a 2FA code.
  The demo lock stays: a session marked demo must prove demo on every connect, or the bot halts it.
- The live bot keeps running while the dashboard is built. Migration (epic 9) moves it over one step at a time.
- Each story lists its acceptance tests; a story is done when they pass on the server in a scratch copy.

## Open questions for Snad
1. Design system: the link to the design files/components to build from.
2. Stack: proposed Next.js (frontend) + FastAPI (backend) + Postgres, like the Nidlo apps. OK, or another?
3. Domain/subdomain for the dashboard on Coolify.
4. Users: who besides you gets an account, and can they add REAL Pocket Option accounts?

---

## Epic 1: Foundations
- 1.1 Repo layout `dashboard/` (frontend + backend), Dockerfiles, Coolify app, health endpoint.
  Done when: Coolify deploys a "hello" build over HTTPS on the chosen domain.
- 1.2 Database and migrations (users, sessions, PO accounts, channels, settings, audit log).
  Done when: migrations run up and down on an empty test DB.
- 1.3 Read-only import of the existing data (`po_demo.db`, `signals.db`) into reporting tables, or direct
  read-only access. Done when: the dashboard shows today's ladders matching the 07:00 report numbers.

## Epic 2: Users, login and 2FA
- 2.1 Sign up by invite, login with email + password (hashed).
- 2.2 TOTP 2FA (authenticator app) with recovery codes; required for every user.
- 2.3 Sessions: idle timeout 30 days, sliding (each visit refreshes it), hard limit 90 days whatever happens.
  Done when: tests show a session dies after 30 idle days and after 90 days even if active.
- 2.4 Step-up 2FA: sensitive actions (add or change a PO session, switch REAL on, change money settings,
  delete a channel, add a user) ask for a fresh 2FA code if the last one is older than a set time.
- 2.5 Roles: owner (you) and user. The owner can create users, attach PO accounts to them, and see everything.
- 2.6 Audit log of every sensitive action (who, what, when), visible to the owner.

## Epic 3: Pocket Option accounts and sessions
- 3.1 Add a PO account per user: label, DEMO or REAL, session frame pasted once (encrypted, never shown again).
- 3.2 Endpoint settings per account: socket URLs for demo and real, with the known defaults pre-filled
  (`demo-api-eu.po.market`, fallback `try-demo-eu.po.market`; real endpoints added once confirmed).
- 3.3 "Test connection" button: connect-only check (login, read balance, demo flag), no order. Shows result.
- 3.4 Several accounts per user, each on or off. The bot runs one worker per active account.
- 3.5 REAL accounts: off by default, switched on only with step-up 2FA and a typed confirmation.

## Epic 4: Channels and signal sources
- 4.1 List of channels/sources with on/off per PO account (today: PocketSignals, Magic Trader on; Evelyn x2,
  Lorenzo off).
- 4.2 Add a channel: Telegram link or id, timezone, format. The recorder starts reading it.
- 4.3 New-channel onboarding: if the format is unknown, collect sample messages (pasted in the dashboard or
  forwarded in Telegram), build and test the parser, then mark the channel ready. Until then it is recorded
  but not traded.
- 4.4 Remove or archive a channel (data kept).
- 4.5 PocketSignals /start nudge settings (quiet time, gap) per bot chat.

## Epic 5: Money and Martingale settings
Per PO account, all editable (step-up 2FA for REAL):
- 5.1 Base stake, expiry, max Martingale levels.
- 5.2 Minimum payout to start (now 70%), hold-below payout mid-ladder (now 70%) and hold time limit (now 24 h).
- 5.3 Caps: max cost of one full ladder, max open exposure, daily loss stop, daily profit target.
- 5.4 Live preview: the stake table for the chosen payout and levels, and what a full loss costs, before saving.
- 5.5 Settings changes apply to new ladders only; running ladders finish on the settings they started with.

## Epic 6: Live view
- 6.1 Bot status per account: connected, demo verified, balance, last heartbeat, HALT state.
- 6.2 Running and scheduled ladders: asset, direction, level, stake, payout, time to result.
- 6.3 Controls: pause/resume new ladders, stop after current ladders, clear HALT (step-up 2FA).
- Built (branch feat/dashboard-live-view): status from the bot's database (last activity, HALT file, balance, today,
  stale warning), ladders with countdowns and next-level cost, 10 s freshness, controls stored as desired state.
  "Connected" and "demo verified" need a heartbeat from the bot, and the controls need the bot to read them: Epic 8.

## Epic 7: Analytics and reports
- 7.1 Date ranges: today, yesterday, last 7 days, last 30 days, all time, custom from/to (date and time).
- 7.2 Summary: start and end balance, P&L, ladders won, full losses, wins per level, deepest Martingale,
  biggest stake, most in one ladder, biggest drop, first-entry win rate vs break-even.
- 7.3 Per channel and per asset tables, with skipped signals (late, not on PO, low payout).
- 7.4 Charts: balance over time, P&L per day, wins per level, payout vs first-entry win rate.
- 7.5 Signal learning: which signal features (payout, accuracy claim, asset type, hour, direction) went with
  wins or losses, with sample sizes and confidence, so we can see false positives and negatives.
- 7.6 Export CSV; the 07:00 Telegram report reads the same numbers.
- Built (branch feat/dashboard-analytics; Snad stopped the 07:00 report, so this page replaces it): page Analytics
  with presets and custom from/to (UTC, or the browser zone with its offset), per account plus an all-accounts total,
  every number of `report.plain()` (tested equal on fixtures and a live copy), balance curve with drawdown, P&L per
  day, won-at levels, per asset and per channel P&L, skip and stop reasons, first-entry win rate split by payout,
  hour, weekday, direction, asset class, channel, accuracy claim and lead time (95% intervals, n < 30 flagged), the
  channels' claims equal to the old appendix scripts, CSV export of ladders and orders, 60 s cache with background
  refresh. Alerts are left for a later epic.

## Epic 8: Bot changes to run from the dashboard
- 8.1 The bot reads accounts, channels and settings from the dashboard DB instead of `config.json`.
- 8.2 One worker per active PO account, isolated (a fault or HALT in one does not stop the others).
- 8.3 Settings reload without a restart; running ladders are never cut.
- Phase A built (branch feat/bot-reads-dashboard): the existing po-demo bot, opt-in with `"settings_source":
  "dashboard"`, pulls channels, money settings and controls every 30 s from an internal bot API on a loopback-only
  port (per-account bot token, stored hashed), applies them to new ladders only, caches the last good config and
  falls back to `config.json`, refuses REAL accounts and invalid data, and reports heartbeat, connection, demo proof,
  balance and the applied version to the Live page. It keeps its own session file. The recorder still reads its
  `config.yaml`. Phase B (one worker per account, sessions from the dashboard): design in
  [epic8-phase-b-workers.md](epic8-phase-b-workers.md).
- Phase B built (branch feat/bot-workers-per-account): opt-in `"bot_mode": "supervisor"` runs one DEMO worker per
  switched-on account (asyncio tasks, own data dir and token, session fetched from the bot API into memory only),
  refuses REAL accounts and duplicate sessions, restarts crashed workers with back-off, drains a switched-off,
  deleted or re-sessioned account, enforces a daily loss stop and profit target per account, and the Live and
  Overview pages show per-account figures (the owner all, a user their own). Open: per-account 07:00 report.

## Epic 9: Migration and hosting
- 9.1 Move the current demo account, channels and settings into the dashboard.
- 9.2 Run old and new side by side read-only, compare numbers, then switch the bot to dashboard config.
- 9.3 Backups of the dashboard DB, and a rollback path to the current `config.json` bot.
- Built (branch feat/epic9-switchover): the recorder can read its channel list and nudge settings from the
  dashboard (opt-in `channels_source: dashboard`, recorder token `bsr_` with read-only scope on the loopback bot API,
  60 s pull with ETag, changes applied without restarting Telegram, onboarding recorded and archived not, cache in its
  data dir, fallback to the cache then `config.yaml`, the list tested equal to the Channels export); the 07:00 report
  wrappers moved to `archive/daily-report/`; [OPERATIONS.md](OPERATIONS.md) runbook (services, ports, paths, backups,
  safe restarts, switching each piece and back, rollback per epic, post-deploy checks, known limits);
  `deploy/po_demo_deploy.sh` (backup, wait for a gap with no ladder, rsync, restart, verify, dry run); the Live page
  shows how long a held ladder has held and that a restart would end it. The po-demo account, channels and money
  settings were moved and switched in Epic 8 (phase A and B deploys).

## Status (2026-12-04)
Epics 1 to 9 built and merged or in review; 3.4/3.5 (several accounts, REAL accounts) and 7.4 to 7.6 are covered by
Epics 8 and 7. Follow-ups:
- Alerts (bot quiet, deep Martingale, daily stop hit): separate branch feat/dashboard-alerts.
- Per-account section in a report or export for workers other than account 1.
- Recorder status on the Live/Health page (source dashboard/cache/file, version, last pull), reported by the recorder.
- Backfill of a channel added in the dashboard (today it is recorded from the moment it is added).
- Use `deploy/po_demo_deploy.sh` for routine po-demo deploys and retire the ad hoc watcher scripts.
- Scheduled `pg_dump` of the dashboard database with rotation.

## Suggested order
1 -> 2 -> 3.1-3.3 -> 7.1-7.3 (first useful release: login and reports) -> 4 -> 5 -> 6 -> 8 -> 9
-> 3.4-3.5 and 7.4-7.6.
