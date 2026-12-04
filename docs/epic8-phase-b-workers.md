# Epic 8 phase B: one worker per Pocket Option account (design note)

Status: built on branch feat/bot-workers-per-account. The section "As built" at the end lists where the build
differs from this proposal and why. Phase A (branch feat/bot-reads-dashboard) lets the single po-demo bot take its channels, money
settings and controls from the dashboard; it still uses its own session file and runs one account. Phase B runs one
isolated worker per switched-on account, with the session coming from the dashboard.

## Goals
- Every switched-on DEMO account trades on its own: a fault, a refused session or a HALT in one never stops another.
- Sessions are pasted once in the dashboard (Epic 3, encrypted) and never written to disk in clear on the host.
- The demo lock, verified TLS, one socket per session and "a running ladder is never cut or re-sized" stay as they
  are today, per worker.

## Shape
- A **supervisor** process (systemd unit `po-workers`, user `po-demo`) asks the internal bot API for the list of
  switched-on accounts it may run (new endpoint `GET /internal/bot/workers`, authenticated with a supervisor token, not
  an account token) and starts one **worker** per account as a child process (not a thread: a crash, a HALT exit or a
  memory leak stays inside one process).
- A worker is today's bot in dashboard mode with three changes: its own data dir
  `/opt/po-demo/workers/<account_id>/data` (own `po_demo.db`, HALT file, cache), its own account token, and the
  session frame pulled from the dashboard instead of `secrets/ssid`.
- The supervisor restarts a worker that exits with an error after a back-off, never one that exited for a HALT or a
  refused session (same rule as systemd's `RestartPreventExitStatus=3 4` today), and stops a worker whose account was
  switched off once it reports no running ladder (stop-after-current semantics, never a kill mid-ladder).

## Sessions from the dashboard
- New endpoint `GET /internal/bot/accounts/{id}/session` returns the decrypted frame to that account's token only, over
  loopback, never logged on either side. The worker keeps it in memory only. The internal app then needs
  `DASHBOARD_SECRET_KEY` (phase A does not), so it stays a separate service with no other routes.
- The dashboard refuses to hand out a session marked REAL, and the worker still runs `parse_auth_frame` (isDemo 1) and
  the full demo proof on every connect.
- One socket per session: the dashboard must refuse to give the same session fingerprint to two accounts, and the
  "Test connection" button must be refused while a worker reports that account connected (extend the phase A guard,
  which only knows the single bot's session file).
- Session replaced in the dashboard: the worker finishes its running ladders on the old socket, then reconnects with
  the new frame (a new config version tells it).

## Data and reports
- Each worker writes its own `po_demo.db`. The dashboard reads one snapshot per account (the Live page and the
  summary become per account; `report.py` already works on one database).
- The 07:00 report gets one section per account, demo first, same layout.
- Migration of today's bot: account 1 = the existing `/opt/po-demo/data` (moved, not copied, while no ladder runs).

## Isolation limits
- All workers share the host, the recorder database (read-only) and the dashboard. Per-worker `MemoryMax`/CPU limits
  need systemd template units (`po-worker@<id>`) instead of child processes; decide when there is more than one
  account in use.
- Exposure is per account; there is no cross-account cap.

## Tests to write then
- Two fake accounts, one HALTs: the other keeps trading and reporting.
- Session handed out only to its own token; REAL refused; same fingerprint on two accounts refused.
- Account switched off with a ladder running: the ladder finishes, then the worker stops.
- Supervisor restart: running ladders are reconciled per worker exactly as today.

## As built (feat/bot-workers-per-account)
- **Workers are asyncio tasks, not child processes.** One supervisor process (`python -m po_demo.bot run` with
  `"bot_mode": "supervisor"`) runs each worker as a task: today's dashboard-mode bot with its own data dir, database,
  HALT file, config cache, Pocket Option socket and token. Why: the bot is I/O bound, a task costs no extra Python
  interpreter per account, the systemd unit and its `RestartPreventExitStatus` stay as they are, and a worker's crash
  is caught by the supervisor (logged with the code line and the exception type, never its text) and restarted with a
  back-off of 5 s doubling to 5 min. A HALT in a worker never ends the process (dashboard mode idles until a
  2FA-confirmed clear), so it does not touch the other workers. What tasks do not give: a memory limit per worker;
  move to `po-worker@<id>` units when there are many accounts.
- **Data dirs**: the legacy account (`legacy_account_id`, default 1) keeps `/opt/po-demo/data` (no move needed, its
  rows get `account_id` 1); every other account gets `/opt/po-demo/data/accounts/<id>/`. That keeps the dashboard's
  one read-only mount (`/opt/po-demo/data`) enough for every account. Each database also carries `account_id` on
  `signals_seen`, `ladders` and `orders` and records its owner in `meta`, so a database moved into the wrong
  account's dir is refused by the bot and shown as empty by the dashboard.
- **Endpoints**: `GET /internal/bot/supervisor/accounts` (id, kind, enabled, has_session, session fingerprint; no
  label, user or frame) and `POST /internal/bot/supervisor/accounts/{id}/worker-token` (switched-on DEMO account with
  a session only; rotates). The supervisor token cannot read configs, sessions or post status; it gets worker
  tokens, and a worker token has exactly an account bot token's rights for its own account.
- **Session refusal by fingerprint**: the supervisor never starts two workers on one fingerprint (a running worker
  keeps its session, otherwise the lowest account id wins; the legacy `secrets/ssid` counts too), and the session
  endpoint refuses (409 `duplicate_session`) while another
  account's bot reports connected on the same session within the last 2 minutes.
- **Legacy session file**: `"session_source": "file"` (default) keeps account 1 on `secrets/ssid`; `"dashboard"`
  fetches it like every other account.
- **Daily loss stop and profit target** (Money page, per account, off by default): enforced only by supervisor
  workers, on the realised P&L of ladders finished today (UTC); once hit no new ladders until the next UTC day,
  running ladders finish; the state and today's P&L go to the Live page.
- **Not built here**: the per-account section in the 07:00 report (it still reads `/opt/po-demo/data/po_demo.db`, the
  legacy account).
