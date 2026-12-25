# binary-signals dashboard

Web dashboard for the Pocket Option DEMO bot and the signal recorder. Epics 1 (foundations), 2 (users, login,
2FA), 3 (Pocket Option accounts), 4 (channels), 5 (money settings), 6 (live view), 7 (analytics) and 8 phase A (the
demo bot reads its settings and controls from here) of
[docs/dashboard-backlog.md](../docs/dashboard-backlog.md): read-only reports, a health page, invite-only accounts with
required TOTP 2FA, per-user Pocket Option accounts with encrypted sessions, the channel list with onboarding and
per-account trading switches, versioned money and Martingale settings per account with a live stake preview, a live
view of the bot with pause/resume/stop/clear-HALT controls, an internal bot API the demo bot pulls its config from
and reports to, and the Postgres schema the later epics build on.

## Layout

```
dashboard/
  backend/    FastAPI (Python 3.12): auth, /api/health, /api/summary; SQLAlchemy 2 + Alembic for Postgres
  frontend/   Next.js (App Router, TypeScript, Tailwind v4), dark theme, blue primary
  docker-compose.yml   frontend + backend + postgres, for Coolify
```

The backend imports `po_demo.report` (from the repo root) for every statistic, so the dashboard and the 07:00
Telegram report use the same definitions. A test checks that every number `plain()` prints matches `/api/summary`.
It also imports the recorder's parser (`recorder/bs/parser.py`, read-only) so the channel onboarding preview parses
samples exactly as the recorder does, and its claims code (`recorder/bs/claims.py` with `store.py`) for the
Analytics page's channels' claims; the image copies only those files and the package's empty `__init__.py`.

## API

- `GET /api/healthz`: liveness for Docker/Coolify, no login, returns only `{"status": "ok"}`.
- `GET /api/health` (signed in): status (`ok` or `degraded`), version, whether each SQLite source is readable and
  how it was copied, whether Postgres is reachable and its migration revision, and whether the bot's `HALT` file
  exists.
- `GET /api/summary?from=&to=` (signed in): `from` inclusive, `to` exclusive. Each is a UTC epoch (seconds or
  milliseconds) or ISO 8601 (`2026-12-02`, `2026-12-02T07:00:00Z`; no zone means UTC). Both optional; none means
  all time. Returns balance start/end, P&L, P&L per UTC day, ladders finished/won/lost all the way/stopped early,
  wins per Martingale level, deepest level, biggest stake, most staked in one ladder, biggest drop, peak money at
  risk, first-entry win rate vs break-even (with a 95% Wilson interval), and one row per source with skipped late
  and not-on-PO counts.
  - Range rule: a ladder belongs to the range of its aligned entry time (created time if it has none); its orders
    and the signals that opened it go with it. Signals that never became a ladder count at the time they were seen.
  - Range presets (Today, Yesterday, 7 days, 30 days, All time, Custom) are turned into UTC in the frontend, in the
    browser's time zone or UTC (picker on the Overview page). "7 days" and "30 days" include today.
- Auth (`/api/auth/*`): `login`, `2fa`, `enrol/start`, `enrol/confirm`, `me`, `step-up`, `logout`, `logout-all`,
  `sessions` (list, `DELETE /sessions/{id}`), `recovery-codes` (step-up).
- Invites: `GET /api/invites/{token}` (preview), `POST /api/invites/accept`.
- Owner only (`/api/admin/*`): `users`, `users/{id}/disable` and `/enable` (step-up), `invites` (list, create with
  step-up, `DELETE` to revoke), `audit?limit=&before=&action=`.
- Pocket Option accounts (`/api/po-accounts`, signed in, scoped to the caller; the owner sees all): `GET` list,
  `GET /meta` (default socket URLs, allowed domains, whether the bot-session guard is on), `POST` create (step-up),
  `PATCH /{id}` (rename; changing socket URLs needs step-up), `PUT /{id}/session` (replace, step-up),
  `POST /{id}/enable` (REAL: step-up and `{"confirm": "<label>"}`), `POST /{id}/disable`, `DELETE /{id}` (step-up),
  `POST /{id}/test` (connect-only check). See "Pocket Option accounts" below.
- Channels (`/api/channels`, signed in): `GET` list (`?archived=true` adds archived ones), `GET /meta`, `GET /trading`
  (the caller's PO accounts, the owner: everyone's, with the channels each trades), `PUT /{id}/accounts/{account_id}`
  (`{"enabled": bool}`, own accounts only). Owner only: `POST` add, `PATCH /{id}`, `POST /{id}/preview` (parse without
  saving), `GET`/`POST /{id}/samples`, `DELETE /{id}/samples/{sample_id}`, `POST /{id}/ready` (step-up),
  `POST /{id}/archive`, `POST /{id}/restore`, `DELETE /{id}` (step-up), `PUT /{id}/nudge`, `GET /export`. See
  "Channels" below.
- Money settings (`/api/money`, signed in, scoped with `owned()`): `GET /meta`, `GET /export`, `GET /{account_id}`,
  `GET /{account_id}/history`, `POST /{account_id}/preview` (`{"values": {...}, "payout_pct": 85}`),
  `PUT /{account_id}` (`{"values": {...}, "expected_version": N, "confirm": "<label>"}`; REAL: step-up, and `confirm`
  when the change raises risk). See "Money settings" below.
- Live view (`/api/live`, signed in, scoped per PO account: the owner all, a user their own): `GET ?account_id=N`
  (bot status, running and scheduled ladders, last 20 finished ladders), `GET /accounts` (the caller's PO accounts
  with desired control state and bot report), `POST /accounts/{id}/control`
  (`{"action": "pause" | "resume" | "stop_after_current" | "clear_halt"}`), `GET /accounts/{id}/history`. See
  "Live view" below.
- Analytics (`/api/analytics`, signed in, scoped like the Overview): `GET ?from=&to=&tz=&account_id=N|all`,
  `GET /claims?from=&to=`, `GET /volume?...&period=day|week|month&group=total|channel|account&limit=&offset=`,
  `GET /export/ladders.csv`, `/export/orders.csv` and `/export/volume.csv` (same parameters). See "Analytics" below.
- Paging: long lists keep their old default page and order and take `limit` (1-500) plus `before=<last key seen>`:
  `GET /api/alerts` (100 per page, newest first), `GET /api/money/{id}/history` and `GET /api/live/accounts/{id}/history`
  (100, `before` = version), `GET /api/admin/invites` (200, `before` = id), `GET /api/admin/audit` (as before). The
  pages show a "Load older" button; the volume table pages with offsets.
- Internal bot API (`/internal/bot/*`, its own app on a loopback-only port, never on the public site; bearer bot
  token): `GET /accounts/{id}/config`, `POST /accounts/{id}/status`, `GET /accounts/{id}/session` (phase B),
  `GET /supervisor/accounts` and `POST /supervisor/accounts/{id}/worker-token` (supervisor token), plus
  `GET /internal/healthz`. See "Bot link" and "Workers per account" below.

Errors from the auth layer are `{"detail": "<plain message>", "code": "<machine code>"}`; the frontend reacts to
the code (`not_authenticated`, `session_expired`, `mfa_required`, `enrol_required`, `step_up_required`,
`forbidden`, `csrf`, `too_many_attempts`, `invalid_credentials`, `invalid_code`, `invite_invalid`).

## Users, login and 2FA (Epic 2)

- **Accounts are invite-only.** The owner account is created once from the command line (see Deploying). The
  owner invites people by email; an invite link works once and for 7 days, and only its SHA-256 is stored. The
  invitee picks a password (12 to 256 characters) and has to set up 2FA before anything else opens.
- **Passwords**: argon2id (argon2-cffi defaults: t=3, 64 MiB, p=4). An unknown email still costs one argon2 check
  against a dummy hash, and both cases answer the same "Email or password is wrong."
- **Lockout**: 5 failed password or 2FA attempts for one email in 15 minutes lock that email for the rest of the
  window (unknown emails lock the same way, so lockout does not reveal which accounts exist); 20 failures from one
  IP in 15 minutes block that IP. Both answer 429.
- **TOTP**: 30 s, 6 digits, SHA-1 (what every authenticator app supports), codes from one step before or after are
  accepted, and a code (or any older one) cannot be used twice: the last accepted time step is stored per user.
  The QR code is rendered on the server as an SVG data URL (segno), so the secret never goes to a third party; it
  is shown once at enrolment. Secrets are encrypted at rest with Fernet, key derived by HKDF-SHA256 from
  `DASHBOARD_SECRET_KEY` (a separate key per purpose, so PO session frames in Epic 3 get their own).
- **Recovery codes**: 10 per user, 80 bits each (`XXXX-XXXX-XXXX-XXXX`), shown once, stored as SHA-256, single use.
  New ones (Account page) need a step-up and replace all old ones.
- **Sessions**: a random 256-bit token in the cookie `__Host-bsdash_session` (HttpOnly, Secure, SameSite=Lax,
  Path=/); the database stores only its SHA-256. Idle expiry is 30 days and slides on use, but the refresh is
  written at most every 5 minutes; the absolute limit is 90 days from login and the idle expiry never passes it.
  The token is replaced when the password + 2FA steps finish (no session fixation). Users can list their devices,
  revoke one, sign out, or sign out everywhere. A password-only session (waiting for the code or for enrolment)
  lives 15 minutes and can reach nothing but the 2FA endpoints.
- **Step-up**: `require_recent_2fa(max_age=15 min)` guards sensitive actions (create invite, disable/enable a user,
  new recovery codes; later PO sessions, REAL switch-on, money settings, channel delete). Older 2FA gives
  `403 step_up_required`; the frontend shows a code prompt, posts it to `/api/auth/step-up` and retries once.
- **Roles**: `owner` and `user`. Owner pages and `/api/admin/*` answer 403 to users. `owned()` in
  `app/auth/deps.py` limits any query on a table with `user_id` to the caller's rows (the owner sees all); Epic 3
  uses it for PO accounts. The bot report (`/api/summary`, `/api/health`) is visible to every signed-in user for
  now, because it is a single bot.
- **CSRF**: cookies are SameSite=Lax and the browser only talks to the same origin, and on top of that every
  POST/PUT/PATCH/DELETE under `/api/` must carry `X-Requested-With: bsdash` or gets 403 `csrf`. A cross-site form
  cannot set a custom header, and a cross-site `fetch` that sets one triggers a CORS preflight, which the API never
  answers with allow headers. Chosen over a double-submit token because it needs no token state and the frontend
  sets it in one place (`apiFetch`).
- **Client IP**: the backend is only reachable through the frontend proxy behind Coolify's Traefik, so it takes the
  last `X-Forwarded-For` entry (the one the proxy added; a forged first hop is ignored). Set
  `TRUST_FORWARDED_FOR=false` if the backend is ever exposed directly.
- **Audit log** (`audit_log`, owner page "Audit log"): login success/failure/lockout, 2FA enrolment, recovery code
  used, recovery codes regenerated, step-up and its failures, invite created/used/revoked, user disabled/enabled,
  session revoked, logout, logout everywhere, owner created. Each row has user, IP, user agent and time.
- **Frontend route protection**: `src/proxy.ts` (Next 16's renamed middleware) sends requests without a session
  cookie to `/login?next=...`; the backend is the authority for validity, stage and role on every call.
- **422 errors** never echo the request body (FastAPI's `input`/`ctx` are stripped), so a rejected request cannot
  send a session frame or a password back out.

## Pocket Option accounts (Epic 3)

Page "PO accounts" (`/po-accounts`). Each user has any number of accounts; the owner sees everyone's, grouped by
user, and can add one for another user.

- **Session frame**: pasted once as the websocket auth frame `42["auth",{"session":"...","isDemo":1,...}]`. DEMO
  accounts get the bot's own check (`po_demo.guard.parse_auth_frame`: isDemo exactly 1 and a session); REAL accounts
  need isDemo 0 or no isDemo, so a session cannot be filed under the wrong kind. Stored with Fernet under its own
  HKDF key (`SecretBox(DASHBOARD_SECRET_KEY, "po-session")`), never returned, never logged, never in the audit log.
  The page shows a fingerprint instead: the first 8 hex of SHA-256 of the frame's `session` value (the same session
  gives the same fingerprint whatever the uid/platform fields say), plus when it was set.
- **Socket URLs** per account: DEMO defaults to `demo-api-eu.po.market` then `try-demo-eu.po.market`; REAL starts
  empty (real endpoints are not confirmed). Every URL must be `wss://` on an allowed domain (`PO_ENDPOINT_DOMAINS`,
  default `po.market,pocketoption.com`, subdomains included), with no user/password, at most 8.
- **Switch on/off**: accounts start off. Switching on does nothing to the bot yet (Epic 8 wires it). DEMO switches
  freely; REAL needs step-up 2FA and the account name typed again (`confirm`). Switching off never needs 2FA.
- **Step-up** (fresh 2FA within 15 minutes): create, replace session, change socket URLs, delete, switch REAL on.
- **Test connection** (DEMO only): uses the bot's client (`po_demo.client.POClient`, verified TLS) and only the
  hard-coded demo hosts. It logs in, waits for `successauth` and a balance event with isDemo 1, stores the balance,
  disconnects. A guard on top of the bot's demo guard refuses any order frame before it reaches the socket, and it
  never writes the bot's HALT file. Timeout `PO_TEST_TIMEOUT_S` (30 s). One test per account per
  `PO_TEST_MIN_INTERVAL_S` (60 s); the attempt counts even when it fails. The result (time, ok, balance, demo flag,
  error) is stored and shown.
- **The live bot's session**: Pocket Option allows one socket per session, so testing the session the po-demo bot
  is using kicks the bot off for a moment. If `PO_DEMO_SSID_PATH` points at a read-only mount of the bot's session
  file, the backend compares fingerprints and refuses that test (and refuses every test if the file cannot be read).
  Without it, the page warns before each DEMO test. The compose files do not mount it yet.
- **Scoping**: every query goes through `owned()`; another user's account id answers 404, as if it did not exist.
- **Audit**: `po_account_created`, `_updated`, `_session_replaced`, `_enabled`, `_disabled`, `_deleted`, `_tested`
  with the acting user, IP, user agent, account id, kind and the account's user (and label on create/delete).

## Channels (Epic 4)

Page "Channels" (`/channels`). One global list of signal sources. Every signed-in user sees it and chooses, per PO
account they own, which ready channels that account trades; only the owner adds and manages channels. The
recorder keeps reading its own `recorder/config.yaml` (unchanged in Epic 8 phase A). The demo bot reads its traded
channels from here only when it runs in dashboard mode (see "Bot link"); in file mode it keeps `/opt/po-demo/config.json`.

- **Ids**: a channel is added by Telegram link (`t.me/name`, `t.me/c/<id>[/<msg>]`), `@username` or numeric id. The
  dashboard stores the Telethon peer (`-100<id>` for a channel, the plain id for a user or bot chat, `@name`) and the
  recorder's bare id (`recorder/bs/store.py: bare_id`, the key the recorder and the bot use). Invite links (`t.me/+...`)
  are refused: they cannot be resolved without Telegram. A `@name` has no bare id until the owner enters the numeric id
  (onboarding only); it cannot be marked ready before that.
- **Timezone**: a fixed offset (`UTC-4`, `-03:00`, `GMT+5:30`, stored as `UTC-4`, `UTC-3`, `UTC+5:30`) or an IANA name
  (`America/New_York`). The recorder's parser reads fixed offsets only, so an IANA zone is turned into the offset in
  force at the sample's time for the preview, and into today's offset in the export (with a warning).
- **Format**: `generic` (the recorder's card parser), `po_signal_bot` (PocketSignals cards, entry on the next 5-minute
  mark) or `custom` (generic plus the channel's own line templates: Python regexes with the groups `asset`,
  `direction`, `time` and optional `expiry`, `tz`; at most 5, 400 characters each). Plus expiry, Martingale levels and
  the rule for pairs written without OTC, as in `recorder/config.yaml`.
- **Status**: `onboarding` (new channels; recorded, never traded), `recording` (ready, tradeable), `archived` (hidden by
  default, never traded, data kept). No account can switch an onboarding or archived channel on.
- **Onboarding**: the owner pastes sample posts (separated by a `---` line, an optional UTC "posted at" for posts whose
  times have no date). "Preview" runs the recorder's own `parse_message` with the channel's settings (or the form's
  unsaved ones) and shows per sample the asset, direction, entry time in UTC and channel time, expiry, Martingale times
  and flags, a result line, or why it is not a signal. Saved samples (at most `CHANNEL_MAX_SAMPLES`, 100) are parsed
  again on every read, so changing the timezone or format re-checks them.
- **Mark ready**: step-up 2FA, a numeric id, and at least `CHANNEL_READY_MIN_SAMPLES` (3) saved samples that parse as
  signals with the current settings. After that, changing how the channel is parsed (timezone, format, templates,
  expiry, levels, OTC rule) needs step-up too; renaming does not.
- **Archive / restore**: archiving removes every account's trading switch for the channel (the audit row lists them);
  restoring brings it back as `recording` if it was ever marked ready, else `onboarding`, with all switches off.
  **Delete** only for an onboarding channel with no samples, with step-up; anything else is archived.
- **Trading switches**: per PO account (`po_account_channels`), scoped by `owned()` (another user's account answers
  404). Switching a channel on for a REAL account needs step-up; switching off never does.
- **Reverse** (owner only, step-up 2FA both ways, `PUT /api/channels/{id}/accounts/{account}/reverse`): under a
  trading switch that is on, for a DEMO account. The bot then trades that channel's signals in the opposite direction
  on that account (PUT becomes CALL, CALL becomes PUT) on every Martingale level of the ladder. It applies to ladders
  that start afterwards; a running ladder keeps its direction. Switching trading off for the channel drops the
  Reverse setting with it. Real and tournament accounts answer 409 `demo_only` (a tournament dry run copies its demo
  account's ladders, reversed ones included). The account's user sees a "Reversed" tag. The bot payload carries
  `reversed_channels` only while one is on, so no other account's config version changes.
- **Instant entry** (owner only, step-up 2FA both ways, `PUT /api/channels/{id}/accounts/{account}/instant`), next
  to Reverse and with the same rules (demo accounts, REAL accounts while real trading is on, 409 `demo_only`
  otherwise, dropped when trading of the channel is switched off): the bot places that channel's first order as soon
  as it sees the signal instead of at its entry time. The account's user sees an "Instant entry" tag. The bot payload
  carries `instant_channels` only while one is on.
- **Nudge** (bot chats only: a positive id or a username ending in `bot`): command, quiet minutes, gap minutes, on/off,
  the same block the recorder's `nudge_loop` reads.
- **Export** (`GET /api/channels/export`, owner): the `channels:` block `recorder/config.yaml` would hold (archived
  channels left out) and, per PO account, the `channels` map of the po-demo `config.json`, to compare with the live
  files before Epic 8. It writes nothing.
- **Import** of today's channels, once, from copies of the live files (it only reads the paths it is given):
  `python -m app.cli import-channels --recorder-config <copy of config.yaml> --po-config <copy of config.json>
  [--account-id N]`. Recorder channels not yet in the dashboard are added as `recording`; existing ones (same peer or
  bare id) are left untouched, so a second run changes nothing. With `--po-config`, its channels are switched on for
  the owner's PO account (the only one, or `--account-id`); switches are only added, never removed.
- **Audit**: `channel_created`, `_updated` (with the changed fields), `_samples_added`, `_sample_deleted`, `_ready`,
  `_archived`, `_restored`, `_deleted`, `_nudge_updated` (before and after), `channel_trading_on` / `_off` (account,
  kind, account's user; `reverse_was_on` / `instant_was_on` when such a channel is switched off),
  `channel_reverse_on` / `_off`, `channel_instant_on` / `_off`, and
  `channels_imported` from the CLI.

## Money settings (Epic 5)

Page "Money" (`/money`, also linked from each account card as "Money settings"). Per PO account: the stake, the
Martingale depth, the payout rules and the caps. A bot in dashboard mode (Epic 8) runs the newest version for every
ladder that starts after it; a bot in file mode keeps reading `/opt/po-demo/config.json`. The daily loss stop and
daily profit target are stored but not enforced by the bot yet.

- **Values** (defaults = today's live demo bot: po_demo defaults plus the live `config.json`):

  | Setting | Default | Rule |
  |---|---|---|
  | Base stake | 1.00 | at least 1.00 (Pocket Option's smallest stake), cents |
  | Expiry | 5 min | 1, 2, 3, 5, 10, 15, 30 or 60 min; with "each signal's own expiry" only used when a signal has none |
  | Expiry source | each signal's own | `signal`: the signal's expiry, else the channel default, else the expiry above; `fixed` (override): the expiry above for every ladder |
  | Martingale levels | 7 | 0 (no Martingale) to 10 |
  | Hard payout floor (`min_payout_pct`) | 60 % | 1 to 100; the bot never opens a first order under it |
  | Minimum payout to start a ladder | 70 % | at or above the floor, at most 100 |
  | Hold below payout (mid-ladder) | 70 % | at or above the floor, at most 100 |
  | Hold time limit | 24 h | more than 0, at most 168 h |
  | Ladder cost cap | off | when on: more than 0 and at least the base stake |
  | Open exposure cap | off | same |
  | Daily loss stop | off | when on: more than 0; no new ladders for the rest of the UTC day once P&L <= -X |
  | Daily profit target | off | when on: more than 0; no new ladders for the rest of the UTC day once P&L >= +Y |

  Every invalid field gets its own plain message (`POST /preview` returns them per field; a save answers 400
  `invalid_settings` with all of them).
- **Staking rule** (po_demo.mg, unchanged): after a loss the next stake is (losses so far + base x payout) / payout, so
  any win recovers every loss and nets about base x payout. A new ladder needs the minimum payout to start and a full
  loss at that payout within the ladder cost cap; a running ladder holds below the hold payout and resumes at the same
  level on a later 5-minute mark, for at most the hold time.
- **Live preview** is computed on the server with `po_demo.mg.ladder` and `ladder_cost` (imported, not copied): for the
  slider payout (50 to 95 %) the stake, total staked and net result per level, the full-loss cost, whether the
  minimum payout, the ladder cost cap, the exposure cap or the last connection-test balance would stop it, the
  break-even win rate of one order (`mg.break_even`) and of the whole ladder (solved from the expected value of the
  rounded stakes; because each win recovers all losses it comes out at the single order's figure, which the page
  shows side by side), and the full-loss cost at 70/80/85/90/92 %. A test checks the preview against `mg.ladder` and
  `mg.ladder_cost` for many payouts, bases and depths.
- **Versions**: every save appends a row to `money_settings` with the full value set, the changed keys, who and when;
  the newest is the current set, the page lists the history. A version applies to ladders that START after it; running
  ladders finish on the settings they started with (Epic 8 enforces this in the bot). A save carries the version it was
  based on (`expected_version`); if someone saved in between it answers 409 `stale`. Saving the same values changes
  nothing.
- **Who may save**: DEMO accounts with a normal session. REAL accounts need step-up 2FA, and a change that raises risk
  also needs the account name typed again (`confirm`): a higher base stake, more levels, a lower floor, minimum to start
  or hold payout, or a cap or target switched off or raised. Switching a cap on or lowering one only needs the 2FA. The
  page shows the old and new values before saving, risk-raising rows tagged.
- **Export** (`GET /api/money/export`; users see their own accounts, the owner all): per account the po-demo
  `config.json` the settings and the channel switches WOULD give, with which keys the bot reads from `config.json`
  today (`min_entry_payout_pct`, `hold_below_pct`, `hold_max_s`, `max_ladder_cost`, `exposure_cap`, found by asking
  `po_demo.config.Settings.apply`) and which it ignores until Epic 8 (`base_stake`, `expiry_s`, `max_level`,
  `min_payout_pct`). Caps that are off are written as 100000, like the live file; the daily stop and target have no bot
  key yet and are listed separately.
- **Import** of the live settings into one account, from a copy of the live file:
  `python -m app.cli import-money-settings --po-config <copy of config.json> --account-id N`. It runs the bot's own
  loader (po_demo defaults, then `Settings.apply`), so the result is what the bot runs with; caps at or above 100000
  become off. When the result equals the account's current version nothing is written, so a second run changes
  nothing. Keys in the file that the bot does not read are reported, not imported.
- **Audit**: `money_settings_saved` (account, kind, account's user, version, changed keys, before and after values,
  risk-raising keys) and `money_settings_imported` from the CLI. The values are not secret.

## Live view (Epic 6)

Page "Live" (`/live`, next to Overview). Since Epic 8 phase B the page has one "Bots" row per PO account (state,
connection and demo proof, heartbeat, today's P&L with a daily-stop tag, ladders) and shows the picked account's
data below. The owner sees every account; a user sees only their own accounts and their figures (this lifts the
owner-only rule for users with accounts); a user without accounts sees a note and the API answers 403 `no_accounts`.
Another user's account answers 404. Overview (`/api/summary?account_id=N`) is scoped the same way. Without
`account_id` the owner gets the legacy database as before.

- **Freshness**: the page polls every 10 s and shows "Data as of hh:mm:ss" (the time of the copy it read). The backend
  keeps a second copy of `po_demo.db` just for this page, refreshed at most every `LIVE_SNAPSHOT_MAX_AGE_S` (10 s), with
  the same read-only backup as the summary copy, which stays at `SNAPSHOT_MAX_AGE_S` (60 s): the Live page never makes
  the summary copy refresh. A test runs a writer with busy timeout 0 against the fixture db while the endpoint copies
  on every request: zero write errors. The newest signal time comes from the regular 60 s `signals.db` copy.
- **Status card**: last bot activity (newest of: order opened, order closed, ladder created, started or ended, signal
  seen, and a `heartbeat_utc` meta key if the bot ever writes one; today it writes none, only `last_signal_id`), the
  HALT file in the mounted data dir, the newest `balance_before` of the bot's orders plus the last connection-test
  balance of the selected account, running and scheduled ladders, and today's (UTC) ladders and P&L with the
  summary's per-day rule (a ladder counts on the day of its aligned entry once it finished or has a P&L).
- **Stale**: the page warns when a signal from a channel the bot copies (dashboard mode: the channels switched on for
  the account in `po_account_channels`; file mode, i.e. a bot that never sent a status or reports `source: file`: the
  chats in its `signals_seen`) was stored by the recorder after the bot's last activity, that signal is at least 60 s old, and the bot has done nothing for
  `LIVE_STALE_AFTER_MIN` (15) minutes. A quiet bot with no new signal is not stale.
- **Ladder controls** (per ladder; own accounts, the owner any; step-up 2FA on a REAL account):
  `POST /api/live/accounts/{id}/ladders/{ladder_id}/control` with `cancel` (scheduled or holding: no further order),
  `stop_after_level` (finish the order in flight, then no next level) or `continue` (undo that). Stored as versioned
  rows in `ladder_controls` (audited `ladder_control_<action>`), sent to the bot in its config, applied within its
  poll interval, and marked applied from the bot's status. A ladder that is not active answers 409
  `ladder_not_active`; `cancel` while an order is open answers 409 `order_open`, because Pocket Option cannot close
  an open order early. Results: `cancelled_by_user`, `stopped_by_user` (counted as stopped early, never full losses).
- **Expiry**: each ladder shows its order length and where it came from (signal, channel default, Money page).
- **Running and scheduled ladders**: asset, direction, channel, current level, stake and payout of the order in flight,
  payout at entry, open time and expected close with a countdown in the browser (on the server's clock), the hold
  state from the bot's note (`holding at level N: payout X% < 70%`), what the ladder has staked so far, and what the
  next level would cost: computed with `po_demo.mg` by replaying the lost levels with their payouts, the same way the
  bot sizes them, at the newest known payout (a test checks it against `mg.ladder` for 70 to 92 % and every level).
  Base stake and Martingale depth are po_demo's defaults (1.00 and 7), which the live bot runs today. The last 20
  finished ladders follow with result, level, staked and P&L.
- **Controls**: Pause new ladders, Stop after current ladders (also pauses new ones), Resume (undoes both), Clear HALT.
  Each is stored as the account's desired state (`bot_controls`, one version per change, the newest is current) with
  history and an audit row; nothing is written to the bot's files and there is no write mount. A bot in dashboard
  mode pulls the state within about 30 s and reports which version it applied (`applied_at`); in file mode nothing
  reaches it, and the page says so. Pause and stop need a normal session on a DEMO account; resume and clear HALT need
  step-up 2FA (the 2FA time is stored as `step_up_at`); on a REAL account all of them need step-up. Repeating the
  current state writes nothing; every clear-HALT request is recorded. The history shows older unapplied requests as
  "superseded".
- **Audit**: `bot_control_pause`, `_resume`, `_stop_after_current`, `_clear_halt` with account, kind, the account's
  user, version, whether the HALT file was present, and the state before and after.

## Analytics (Epic 7)

Page "Analytics" (`/analytics`). It replaces the 07:00 Telegram report, which Snad stopped: every number that report
sent, for any range, per account, plus more.

- **Range and time zone**: Today, Yesterday, 7 days, 30 days, All time, or Custom from/to with date and time. UTC by
  default (like the report); the switch offers the browser's zone with its offset (`Africa/Accra (this browser,
  UTC+00:00)`). Presets and custom times are turned into UTC epochs in the browser; the zone (`tz`, an IANA name) is
  also sent so per-day rows, hour-of-day and weekday splits use it. A bad zone answers 422.
- **Accounts**: `account_id=N` is one PO account (the owner any, a user only their own; another user's answers 404).
  `account_id=all` is the total of every account the caller may see (the owner: all of them plus the legacy
  database; a user: their own) with one row per account. Balances are added up per account (each account's own first
  balance in the range), ladders and orders are merged with ids kept apart, so drawdown and risk are those of the
  combined balance. An account whose copy cannot be read is left out and named in `unavailable`.
- **The report's numbers** (`summary`, same shape as `/api/summary`): balance start/end and change, P&L per day,
  ladders finished/won/lost all the way/stopped early, wins per level, deepest Martingale, biggest stake, most in one
  ladder, biggest drop, first entry right with the 95% Wilson interval against break-even at the average payout, and
  one row per source with its skips. They come from `po_demo.report`'s own helpers through `app/summary.py`. Tests
  rebuild the `report.plain()` text from these numbers and compare it with `plain()` on the same rows, for all time
  and for several ranges, on the fixture and on a `.backup` copy of the live database (identical).
- **More**: the balance curve after every settled order with its running high (the shaded gap is the drawdown,
  thinned to at most 1,500 points, always keeping the lows), signals not traded by reason (late, not on Pocket
  Option, could not be read, low payout, cost cap, exposure cap, asset closed, paused, daily stop), stopped-early
  ladders with their reasons and notes, and one row per Pocket Option asset (asset class, ladders, won, full losses,
  P&L, deepest level, first-entry rate, skipped signals; the definitions of `report.group_stats`, checked by a test).
- **Charts** (no chart library: the page needs five simple shapes, built from SVG and plain elements, which render
  in jsdom tests and add nothing to the shared bundle): balance with drawdown shading, P&L per day, won-at level,
  first-entry win rate by payout and by hour with interval whiskers and the break-even tick, P&L by asset (best and
  worst 10) and by channel.
- **Signal features vs outcome**: for every settled first order (level 0, win or loss, the report's definition), the
  win rate with n, 95% interval and break-even at that split's payout, split by payout at entry, hour of day and
  weekday (in the chosen zone), direction, asset class (Forex OTC, Forex, Crypto, Stocks, Commodities, Indices),
  channel (a shared ladder counts for each channel), the source's own accuracy claim (PocketSignals cards, the
  recorder's `accuracy_NN` flag in `signals.db`) and lead time (signal seen to entry). Splits with fewer than 30
  entries are greyed and tagged "too small". No verdicts are drawn.
- **Reverse: as posted vs opposite** (`reverse` in the response): ladders traded as posted vs reversed side by side
  (ladders, won, full losses, P&L, first-entry rate with 95% interval and break-even at the average payout, the
  `report.group_stats` definitions), and a shadow comparison per channel and for all channels, from day one and for
  channels never switched: every settled first entry judged as posted and as the opposite direction (a win as posted
  is a loss the other way; ties are not first entries and count on neither side). Only recorded outcomes are used,
  no extra trades. Each ladder stores `direction` (traded), `signal_direction` (as posted) and `reversed`; rows from
  before the switch existed count as posted. The ladders CSV has both new columns.
- **Instant entry vs at the entry time** (`instant` in the response): ladders whose first order waited for the entry
  time vs went in as soon as the signal was seen, with the same figures and the average seconds from the scheduled
  time to the first order (negative = earlier). Rows from before the switch count as scheduled. The Live page tags
  instant ladders; the ladders CSV has `instant`, `scheduled_entry_utc`, `placed_utc`, `seen_to_place_s` and
  `schedule_to_place_s`.
- **Channels' claims** (`/api/analytics/claims`, paper, unverified; channel data, so every signed-in user sees it):
  per channel the recorder's own `bs.claims` numbers for the range (signals per day, OTC %, Deriv %, late %, claimed
  first-entry rate with interval, level histogram, sequences won vs break-even, results never posted, after the day's
  first full loss), the per-day sequences as posted (channel time) and yesterday's line. Channel timezone and
  Martingale depth come from the `channels` table the recorder writes from its config.yaml. A test runs the
  recorder's `claimed_strategy.py --days 14 --compact` and `day_loss_check.py --yesterday` on the same `signals.db`
  and gets the same lines. The recorder's `claims.load` gained optional `since`/`until` arguments for past ranges;
  without them it behaves as before.
- **Traded volume** (`/api/analytics/volume`, scoped like the page, same range and time zone): per day, ISO week
  (Monday first) or month, for all channels together, each channel or (with `account_id=all`) each account: volume
  (the stakes of every order placed, all Martingale levels; a `failed` order opened nothing and counts zero),
  orders, ladders, won, lost all, stopped early, P&L, return on volume (P&L / volume), average and biggest ladder
  volume (the Martingale exposure), biggest single stake and deepest level, plus the range's totals. A ladder counts
  in the period of its entry (the P&L-per-day rule), for the channel that opened it, so channel rows add up to the
  total; a ladder that placed no order adds nothing. Newest period first, 31 rows per page (API default 50, max
  500); the CSV has every row and the totals last. Read from the same snapshot rows (stakes were already in
  `po_demo.db`'s `orders`), cached 60 s; no bot or schema change.
- **CSV export**: ladders and orders of the range, with an `account_id` column, scoped like the page; text cells
  that a spreadsheet would run as a formula get a leading quote.
- **Speed**: every query reads the 60 s snapshot copies. Rows are read once per snapshot refresh; a result is fresh
  for 60 s per (accounts, range, zone) and then served at once while one background refresh replaces it. Measured on
  this (busy, shared) server: the live-sized copy (432 ladders) answers in about 0.2 s including the first snapshot
  copy; a synthetic 50,000-ladder database takes about 8.7 s the first time, about 30 ms cached and about 0.1 s when
  stale (refresh in the background).
- **Not in scope**: alerts (a full loss, a drop past a limit, a quiet bot) are a later epic; the page only shows
  numbers.

### Fresh stats and archive periods

- **Start fresh stats** (owner only, step-up 2FA, `POST /api/stats/epochs` with `account_id` or null for every
  account and an optional `label`, audited as `stats_epoch_started`): records a stats epoch (time, label, who) in
  `stats_epochs` (migration 0016). Nothing in the bots' data changes; no ladder is deleted.
- From then on the default figures of the account start at its newest epoch (its own or an all-accounts one):
  Analytics (summary, charts, Reverse and Instant splits), the Traded volume panel and its CSV, the ladders and orders
  CSV, the Live page's traded today / week / month cards (still calendar periods, but nothing before the epoch),
  Today on Live and the Overview summary. Live also shows **P&L since fresh start** (sum of ladder P&L from the
  epoch); the balance stays the real current balance. The all-accounts view cuts each account at its own newest
  epoch.
- A ladder belongs to the period of its entry time (aligned entry, else created), so a ladder running at the reset
  stays in the period it started in.
- **Periods** (`GET /api/stats/periods?account_id=`): Current (since the newest epoch), one archive period between
  each two epochs, the period before the first epoch, and All time. Picking an archive period or All time on
  Analytics sends its `from`/`to` with `epoch=none` to every figures endpoint and to the CSV links, so each period is
  viewable and exportable. `epoch=none` reads every ladder; `epoch=current` is the default.
- **Undo** (owner only, step-up 2FA, `DELETE /api/stats/epochs/{id}`, audited as `stats_epoch_undone`): only the
  newest epoch of its scope (409 `not_latest` otherwise); the row is kept with `removed_at`, and its period merges
  back into the one before.
- Cost: the epoch cut is one pass over the cached rows (about 0.2 s on the 50,000-ladder fixture on this busy
  server) and is part of each cached result; Live adds one SUM over the snapshot's ladders.

## Bot link (Epic 8 phase A)

The existing po-demo bot can take its channels, money settings and controls from the dashboard. It is opt-in per bot:
`"settings_source": "dashboard"` in its `config.json` (default `"file"`: exactly the old behaviour, the dashboard is
never contacted). The design for one worker per account (phase B) is in
[docs/epic8-phase-b-workers.md](../docs/epic8-phase-b-workers.md).

- **Transport**: a second app (`app/botapi/app.py`, compose service `bot-api`) with only `/internal/*` routes,
  published on `127.0.0.1:9502`. The public app never mounts `/internal` (a test checks it answers 404), the frontend
  proxy only forwards `/api/*`, and nginx only proxies to the frontend. The bot gets no database credentials.
- **Bot token**: one per DEMO account, created or rotated with
  `python -m app.cli bot-token --account-id N` (prints the token once on stdout, everything else on stderr;
  `--revoke` deletes it). Only its SHA-256 is stored (`bot_tokens`); rotating makes the old one fail at once. Every
  call sends `Authorization: Bearer <token>`; a token for another account answers 403 `wrong_account`. Audit:
  `bot_token_created`, `_rotated`, `_revoked` (never the token).
- **Config** (`GET /internal/bot/accounts/{id}/config`, every 30 s): the account (id, kind, enabled), the channels it
  trades (`account_channel_map`, the same as the Channels export), the newest money settings (the same values as the
  Money export, including base stake, expiry, Martingale levels and payout floor), the controls (pause, stop after
  current, a clear-HALT request with whether it was 2FA-confirmed) and a `version`: a hash of all of it, also sent
  as the ETag (`If-None-Match` answers 304). The bot checks the payload with `po_demo.dashboard.parse_config` (money
  values through `po_demo.money_rules.validate`, the function the dashboard saves with) and refuses REAL accounts.
- **Status** (`POST .../status`, every 30 s and on every change): heartbeat, connected, demo verified, balance,
  applied config version, money and control versions, state (`running`, `paused`, `stopping`, `stopped`, `disabled`,
  `halted`), where its settings come from (`dashboard`, `cache`, `file`), HALT reason, ladders running/scheduled, a
  note. One row per account (`bot_status`); the control version it applied gets `applied_at`.
- **Live page**: a "Bot link" panel per account: connected, demo verified, heartbeat age, state, settings source,
  applied vs newest saved version (and money version), a warning when the bot has not reported for 2 minutes, and a
  warning when it has run another version than the newest saved one for more than 2 minutes.
- **What the bot does with it** (see `po_demo/README.md`): new settings apply to ladders that start after them,
  never to a running one; pause = no new ladders, running ones finish; stop after current = pause, then once no
  ladder runs it closes its Pocket Option socket and idles (the process stays up), resume reconnects; an account
  switched off counts as paused; clear HALT removes the HALT file only when the file records its cause and the request
  was 2FA-confirmed after that cause; the demo lock is never switched off. Dashboard down or invalid data: the last
  good config from its cache, else `config.json`.

## Workers per account (Epic 8 phase B)

Opt-in on the bot (`"bot_mode": "supervisor"`, see `po_demo/README.md`); without it nothing changes.

- **Supervisor token**: `python -m app.cli supervisor-token` (prints it once on stdout; `--revoke` deletes it; only
  its SHA-256 is stored in `supervisor_tokens`; audit `supervisor_token_created`, `_rotated`, `_revoked`). It may
  only list accounts (`id`, kind, enabled, has a session, session fingerprint) and get a worker token per
  switched-on DEMO account with a session (REAL 403 `real_refused`, off 409 `disabled`, no session 409
  `no_session`). A worker token (`worker_tokens`, one per account, rotated on each request, audit
  `worker_token_issued`) has the rights of that account's bot token, nothing more.
- **Session** (`GET /internal/bot/accounts/{id}/session`, own account only): the decrypted frame and its
  fingerprint, `Cache-Control: no-store`, audit `bot_session_fetched` (account, `via` worker or bot, never the
  frame). Refused for REAL, switched-off and session-less accounts, and with 409 `duplicate_session` while another
  account's bot reports connected on the same session (2 min). The bot-api service needs `DASHBOARD_SECRET_KEY` for
  this; without it the route answers 503 `session_unavailable` and everything else works. "Test connection" on the
  PO accounts page is refused (409 `bot_session`) while a bot is connected on that session.
- **Per-account data**: the legacy account (`PO_DEMO_LEGACY_ACCOUNT_ID`, default 1) is `PO_DEMO_DB`; every other
  account is `<dir of PO_DEMO_DB>/accounts/<id>/po_demo.db`, each with its own HALT file. A database whose recorded
  owner is another account is shown as empty. Status rows get `daily_pnl` and `daily_stop` (`loss_stop`,
  `profit_target`).
- **Daily limits**: Money settings `daily_loss_stop` and `daily_profit_target` (off by default), enforced by
  supervisor workers only.

## Recorder link (Epic 9)

Opt-in on the recorder (`channels_source: dashboard` in its `config.yaml`, see `recorder/README.md`); without it the
recorder never contacts the dashboard.

- **Recorder token**: `python -m app.cli recorder-token` (prints it once on stdout; `--revoke` deletes it; one at a
  time, only its SHA-256 is stored in `recorder_tokens`; audit `recorder_token_created`, `_rotated`, `_revoked`).
- **Scope**: the token reaches only `GET /internal/recorder/channels` on the bot API. Bot, worker and supervisor
  tokens answer 401 there, and the recorder token answers 401 on every `/internal/bot/*` route. The public app does
  not mount `/internal` (404).
- **Payload**: `{schema: 1, channels: [...], warnings, version}`. The channel entries are built by
  `recorder_config.recorder_channels`, the same function as the Channels export's `recorder_yaml`, so the two cannot
  differ: onboarding and recording channels (onboarding ones are recorded, never traded), archived ones left out, the
  nudge block for chats that have it switched on, each entry with its `status`. `version` hashes the entries, sent as
  the ETag (`If-None-Match` answers 304). A channel in an IANA zone is written with today's fixed offset, so the
  version changes by itself after a daylight-saving switch and the recorder picks up the new offset within a minute.
- **Live page**: a ladder that holds for a low payout shows how long it has held (since its last order settled) and
  that a bot restart would end it with its losses.

## Alerts

Page **Alerts** (`/alerts`). Each user sets rules per PO account they can see (a user their own, the owner every
account); defaults are on for the account's own user only, so the owner gets alerts on another user's account only
after switching rules on there.

| Rule | Fires when | Threshold (default) |
|---|---|---|
| `bot_quiet` | the bot did nothing while a signal from its channels waited (the Live page's stale check: the account's switched-on channels in dashboard mode, the chats in `signals_seen` in file mode), or a bot in dashboard mode sent no status report | minutes (15) |
| `disconnected` | a fresh status report says not connected or demo not verified, for the whole threshold | minutes (5) |
| `halt` | the HALT file exists or the bot reports halted | - |
| `deep_mg` | a running ladder is at this Martingale level or deeper (one alert per ladder) | level (5) |
| `long_hold` | a running ladder has been holding for longer than this | minutes (30) |
| `daily_stop` | the bot reports the daily loss stop or profit target hit (per UTC day) | - |
| `full_loss` | a ladder ended as a full loss within the last hour (sent once, never "resolved") | - |
| `low_balance` | the balance (status report, else the newest order) is under this; off by default | dollars (100) |
| `out_of_sync` | the bot's applied config version differs from the newest saved one for longer than this | minutes (5) |

- **Evaluator**: a thread in the backend (it has the read-only data mounts; bot-api has none), every
  `ALERTS_INTERVAL_S` (30 s), only when `ALERTS_ENABLED` is set. A Postgres advisory lock keeps it to one evaluator.
  It reads the same snapshot copies as the Overview (60 s) and `bot_status`. One alert per condition until it clears,
  then one "resolved" alert; a condition that clears before its minimum time sends nothing; a rule or account switched
  off closes its open alerts silently; rules whose data could not be read in a round are left as they are.
- **Delivery**: every alert goes to the in-app list (`GET /api/alerts`, last 100, unread count, `POST
  /api/alerts/read`). Its Telegram copy goes to the user's linked chat unless quiet hours are on (per user, with a
  time zone), the user already got `max_per_hour` (20) Telegram messages in the last hour, or no chat is linked; the
  list shows which. `POST /api/alerts/test` sends a test alert, at most once a minute.
- **Telegram**: the dashboard's own bot (Bot API token in `TELEGRAM_BOT_TOKEN`, never logged; unset = in-app only).
  Linking: `POST /api/alerts/telegram/code` gives a one-time code (10 min, SHA-256 stored, a new one replaces the
  last); the user sends it to the bot (`t.me/<bot>?start=<code>`); the evaluator reads the bot's updates each round
  and links the private chat that sent a valid code. The owner can set a chat id by hand with step-up 2FA (`PUT
  /api/alerts/users/{id}/telegram`). The bot only ever writes to linked chats (and answers a chat that sent it a
  code). Audit: `alert_rules_changed`, `alert_prefs_changed`, `alert_link_code_created`, `alert_telegram_linked`,
  `alert_telegram_unlinked`, `alert_telegram_set_by_owner` (chat ids with the last 4 digits only).

## Reading the bots' live SQLite safely

`po_demo.db` and `signals.db` are WAL databases written all the time by other users (`po-demo`, `root`). The
dashboard never writes to them and never queries them directly:

1. At most every `SNAPSHOT_MAX_AGE_S` (60 s) it copies the source into its own temp dir (`SNAPSHOT_DIR`) and every
   request reads that copy. Copies are swapped in atomically.
2. First choice: open the source with `mode=ro` and use SQLite's online backup API. In WAL mode a reader never
   blocks the writer (tested with a writer using busy timeout 0 while snapshots run: zero write errors).
3. On a read-only bind mount this needs the bot's `-shm` file to exist. When it does not (bot stopped cleanly),
   the `mode=ro` open fails, and the backend falls back to copying the raw `db` + `-wal` files and opening the copy.
   `/api/health` shows which method worked (`sqlite_ro` or `file_copy`) and the last error.
4. If a refresh fails but an older copy exists, the API keeps serving the older copy and health marks it `stale`.

Docker volumes (both read-only):

| Host | Container | Env |
|---|---|---|
| `/opt/po-demo/data` | `/data/po-demo` | `PO_DEMO_DB=/data/po-demo/po_demo.db` |
| `/opt/binary-signals/data` | `/data/binary-signals` | `SIGNALS_DB=/data/binary-signals/signals.db` |

The backend runs as uid 10001; the data files are mode 0644 and the dirs 0755, so it can read them without any
change on the host. Checked on the server with the built image, a temp WAL db on a `:ro` mount and a concurrent
writer: `sqlite_ro` worked with the writer running, `file_copy` took over with no `-shm` present.

## Environment variables

Backend:

| Variable | Default | Meaning |
|---|---|---|
| `DATABASE_URL` | unset | Postgres URL (`postgres://`, `postgresql://` or `postgresql+psycopg://`). Unset: health says "not configured", migrations are skipped on start and sign-in answers 503. |
| `DASHBOARD_SECRET_KEY` | unset | At least 32 characters; encrypts the 2FA secrets and the Pocket Option session frames (separate derived keys). **Required in production** (the app refuses to start without it). Elsewhere a random per-process key is used. Changing or losing it means every user has to set up 2FA again and paste every PO session again. |
| `COOKIE_SECURE` | `true` | `false` only for local development over plain http on a host other than localhost (the cookie is then `bsdash_session` without `Secure`). |
| `TRUST_FORWARDED_FOR` | `true` | take the client IP from the last `X-Forwarded-For` entry (see above) |
| `PO_DEMO_DB` | `/data/po-demo/po_demo.db` | bot database (read-only) |
| `SIGNALS_DB` | `/data/binary-signals/signals.db` | recorder database (read-only) |
| `SNAPSHOT_DIR` | `/tmp/bsdash-snapshots` | where the copies live |
| `SNAPSHOT_MAX_AGE_S` | `60` | refresh interval |
| `LIVE_SNAPSHOT_MAX_AGE_S` | `10` | refresh interval of the Live page's own `po_demo.db` copy |
| `LIVE_STALE_AFTER_MIN` | `15` | minutes without bot activity, while a signal waits, before the Live page says stale |
| `APP_ENV` | `production` | `production` hides `/api/docs` and `/api/openapi.json` and requires `DASHBOARD_SECRET_KEY` |
| `PO_ENDPOINT_DOMAINS` | `po.market,pocketoption.com` | domains (and their subdomains) a Pocket Option socket URL may use |
| `PO_DEMO_SSID_PATH` | unset | read-only path to the demo bot's session file; when set, testing that session is refused |
| `PO_TEST_TIMEOUT_S` | `30` | connection test timeout |
| `PO_TEST_MIN_INTERVAL_S` | `60` | minimum gap between two tests of one account |
| `CHANNEL_READY_MIN_SAMPLES` | `3` | saved samples that must parse as signals before a channel can be marked ready |
| `CHANNEL_MAX_SAMPLES` | `100` | saved onboarding samples per channel |
| `ALERTS_ENABLED` | `false` (compose: `true`) | run the alerts evaluator in this process |
| `ALERTS_INTERVAL_S` | `30` | seconds between evaluator rounds (minimum 5) |
| `TELEGRAM_BOT_TOKEN` | unset | Bot API token of the dashboard's own alerts bot; unset = alerts in the dashboard only |
| `TELEGRAM_BOT_USERNAME` | unset | the bot's username without `@`, for the t.me link on the Alerts page |
| `TELEGRAM_API_BASE` | `https://api.telegram.org` | tests only; production refuses any other value |
| `DASHBOARD_URL` | `https://binary.snadstudio.com` | links in alert messages |

Frontend: `BACKEND_URL` (default `http://localhost:8000`), read at request time by the `/api/*` proxy route.

Compose: `POSTGRES_PASSWORD` and `DASHBOARD_SECRET_KEY` (both required), `PO_DEMO_DATA_DIR`, `SIGNALS_DATA_DIR`
(host paths, default the `/opt` data dirs), `BOT_API_PORT` (loopback port of the internal bot API, default 9502;
`compose.coolify.yml` has 9502 written out).

## Run locally

Backend (from `dashboard/backend`; `../..` puts `po_demo` on the path; needs a local Postgres for sign-in):

```bash
uv venv --python 3.12 .venv && VIRTUAL_ENV=.venv uv pip install -r requirements-dev.txt
export DATABASE_URL=postgresql://user:pass@localhost:5432/bsdash_dev
.venv/bin/alembic upgrade head
PYTHONPATH=.:../.. .venv/bin/python -m app.cli create-owner --email you@example.com
PO_DEMO_DB=/path/to/copy/po_demo.db SIGNALS_DB=/path/to/copy/signals.db APP_ENV=development \
  PYTHONPATH=.:../.. .venv/bin/uvicorn --factory app.main:create_app --reload --port 8000
```

Use a copy of the databases on your machine, never the live `/opt` files over a network share. Browse via
`http://localhost:3000`: browsers accept the `Secure` session cookie on localhost.

Frontend (from `dashboard/frontend`):

```bash
npm ci
BACKEND_URL=http://localhost:8000 npm run dev   # http://localhost:3000
```

## Tests

```bash
# backend: needs Docker for a throwaway postgres:16-alpine (container bsdash-test-pg-*, removed afterwards),
# or set TEST_DATABASE_URL to an empty database
cd dashboard/backend
APP_ENV=testing .venv/bin/python -m pytest -q
.venv/bin/ruff check .
# optional: Analytics parity on .backup copies of the live databases (see tests/test_analytics_live_copy.py)
BSDASH_LIVE_COPY_DIR=/path/to/copies APP_ENV=testing .venv/bin/python -m pytest -q tests/test_analytics_live_copy.py

# frontend
cd dashboard/frontend
npm run lint && npm run typecheck && NODE_ENV=test npx vitest run && npm run build
```

Tests use temp files only: the fixture `po_demo.db` is built with the bot's own `Store` in pytest's `tmp_path`.
The Pocket Option tests never reach Pocket Option: `tests/fake_po.py` is an in-memory server speaking the demo
handshake (it fails the socket if an order frame arrives), plugged in through `app.state.po_connect`, and one test
runs the same handshake over a real websocket on 127.0.0.1.
The auth tests run against a second database in the same throwaway Postgres and move a fake clock
(`app.clock.now`) to prove the 30-day idle and 90-day absolute limits, TOTP replay, lockout windows and invite
expiry.

## Database migrations

```bash
cd dashboard/backend
DATABASE_URL=postgresql://... .venv/bin/alembic upgrade head     # or: downgrade base
```

The backend container runs `alembic upgrade head` on start when `DATABASE_URL` is set (one replica only).
Schema: revision `0001` has `users`, `auth_sessions`, `po_accounts`, `channels`, `settings`, `audit_log`;
`0002` adds session token hash, stage, last 2FA time, IP and user agent to `auth_sessions`, TOTP state and
`disabled_at` to `users`, IP and user agent to `audit_log`, and the tables `invites`, `recovery_codes` and
`login_failures`. Upgrading to `0002` deletes any `auth_sessions` rows (they have no token hash). `0003` adds to
`po_accounts` the session fingerprint and the time it was set, and the last connection test (time, ok, balance,
demo flag, error); it changes no existing rows. `0004` gives `channels` the Telethon peer, parser fields (templates,
expiry, Martingale levels, OTC rule, incoming only), status, nudge and ready/archive times, makes `chat_id` nullable,
drops the unused `enabled` column, and adds `channel_samples` and `po_account_channels`; its downgrade puts `enabled`
back (true for `recording`) and deletes channels without a numeric id. `0005` adds `money_settings` (one row per saved
version of an account's money settings, cascade-deleted with the account); it changes no existing rows, and its
downgrade drops the table with every saved version. `0006` adds `bot_controls` (one row per recorded pause, resume,
stop or clear-HALT request of an account, cascade-deleted with the account); it changes no existing rows, and its
downgrade drops the table with the whole control history. `0007` adds `bot_tokens` (SHA-256 of each account's bot
token), `bot_status` (the bot's newest report per account) and `bot_controls.step_up_at`; it changes no existing rows
(old clear-HALT requests keep `step_up_at` empty, so the bot never acts on them), and its downgrade drops both tables
(every bot token stops working) and the column. `0008` adds `supervisor_tokens`, `worker_tokens` (cascade-deleted
with the account) and `bot_status.daily_pnl`/`daily_stop`; it changes no existing rows, and its downgrade drops
both tables (the supervisor and its workers stop being able to call) and the two columns. `0009` adds
`recorder_tokens`; it changes no existing rows, and its downgrade drops it (a recorder in dashboard mode then gets 401
and keeps its cached list). `0011` adds `ladder_controls` (per-ladder Live page requests, cascade-deleted with the
account); it changes no existing rows, and its downgrade drops the table with that history. `0013` adds
`po_account_channels.reverse` (boolean, default false, so every existing switch stays as posted); its downgrade drops
the column, and with it any Reverse that was on. `0015` adds `po_account_channels.instant` (boolean, default false);
its downgrade drops the column, and with it any Instant entry that was on. `0016` adds `stats_epochs`; its
downgrade drops it (every fresh start is forgotten, figures count from the first ladder again). Secret columns
(`totp_secret_enc`, `session_enc`) hold ciphertext only. The `settings` key/value table from `0001` stays unused.

## Deploying with Coolify (binary.snadstudio.com)

1. Coolify: New resource, Docker Compose, this GitHub repo and branch, base directory `/`, compose file
   `/dashboard/docker-compose.yml`. Coolify builds the backend with the repo root as context (it needs `po_demo/`).
2. Environment: set `POSTGRES_PASSWORD` (long random) and `DASHBOARD_SECRET_KEY` (for example
   `python3 -c "import secrets; print(secrets.token_urlsafe(48))"`), and keep a copy of the key somewhere safe.
   Leave the data dir defaults unless the paths change.
3. Domain: give only the `frontend` service the domain `https://binary.snadstudio.com` (port 3000). The DNS A
   record already points at 173.212.231.131; Coolify's proxy gets the certificate. `backend` and `postgres` get no
   domain and stay on the internal network; the frontend proxies `/api` to `http://backend:8000`.
4. Deploy, then create the owner once, in the backend container (Coolify terminal, or
   `docker exec -it <backend container> python -m app.cli create-owner --email you@example.com`). The password is
   asked twice and not echoed. Sign in at `/login`, scan the QR code, save the recovery codes.
5. Open `/health`: both data sources should say "Readable", Postgres "Reachable", migration `0010`.
6. Compare Overview > "All time" with the latest 07:00 report: the report is all-time, so the numbers should match
   (up to the ladders that finished between 07:00 and now).

The named volume `bsdash-pg` holds the dashboard database; back it up before Epic 9 moves config into it.

### Switching the demo bot to the dashboard (Epic 8 phase A)

1. After the deploy, `curl -s http://127.0.0.1:9502/internal/healthz` on the server answers `{"status":"ok"}` and
   `curl -s -o /dev/null -w '%{http_code}' https://binary.snadstudio.com/internal/healthz` answers 404.
2. In the dashboard: switch the bot's PO account on, check its channels and money settings (import them first with
   the CLIs above so they equal the live `config.json`).
3. The owner creates the token on the server and writes it straight into the bot's secrets, never on screen:
   `( umask 077; docker exec $(docker ps -q -f name=backend-<app>) python -m app.cli bot-token --account-id N > /opt/po-demo/secrets/dashboard_token ) && chown po-demo: /opt/po-demo/secrets/dashboard_token && chmod 400 /opt/po-demo/secrets/dashboard_token`.
4. Add `"settings_source": "dashboard", "dashboard_account_id": N` to `/opt/po-demo/config.json` (backup first),
   run `sudo -u po-demo /opt/po-demo/venv/bin/python -m po_demo.bot check` (it prints the pulled config, no secret),
   and restart po-demo only when no ladder is running. Switching back: set `"settings_source": "file"` (or remove the
   key) and restart the same way.

### Switching po-demo to one worker per account (Epic 8 phase B)

1. Deploy with `DASHBOARD_SECRET_KEY` on the `bot-api` service too (both compose files pass it); `/health` shows
   migration `0008`.
2. The owner creates the supervisor token on the server and writes it straight into the bot's secrets:
   `( umask 077; docker exec $(docker ps -q -f name=backend-<app>) python -m app.cli supervisor-token > /opt/po-demo/secrets/supervisor_token ) && chown po-demo: /opt/po-demo/secrets/supervisor_token && chmod 400 /opt/po-demo/secrets/supervisor_token`.
3. With no ladder running: back up `config.json` and `data/po_demo.db` (`sqlite3 .backup`), add
   `"bot_mode": "supervisor"` next to `"settings_source": "dashboard"`, run `po_demo.bot check`, restart po-demo.
   Switching back: remove `bot_mode` (or set `"single"`) and restart the same way.

### Switching the recorder to the dashboard (Epic 9)

1. Deploy; `/health` shows migration `0009`. Check the Channels export equals the live `config.yaml` channels
   (see [docs/OPERATIONS.md](../docs/OPERATIONS.md), "Recorder: file and dashboard").
2. The owner creates the recorder token straight into the recorder's secrets, never on screen:
   `( umask 077; docker exec $(docker ps -q -f name=backend-<app>) python -m app.cli recorder-token > /opt/binary-signals/secrets/recorder_token ) && chmod 400 /opt/binary-signals/secrets/recorder_token`.
3. Back up `config.yaml`, set `channels_source: dashboard`, restart binary-signals (its restart never cuts a
   ladder). Switching back: `channels_source: file` and restart.

All services, ports, paths, deploy and rollback steps: [docs/OPERATIONS.md](../docs/OPERATIONS.md).
