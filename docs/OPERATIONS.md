# Operations runbook

Everything that runs for binary-signals on the server (personal-vps), where it keeps its files, how to deploy each
piece without losing a ladder, how to switch each piece between its old file mode and the dashboard and back, and
how to roll back each epic. Paths only: no secret value is ever written here, printed, or pasted into chat.

The same host also runs MT5, crypto and casino bots and other Coolify apps. Nothing in this runbook touches them.

## 1. Services and containers

| Piece | Runs as | Where | Port | Restart cost |
|---|---|---|---|---|
| Recorder `binary-signals` | systemd unit `binary-signals.service` (root, Nice 10, CPUQuota 25%, MemoryMax 300M) | `/opt/binary-signals` (code + `venv/`) | none (outbound Telegram only) | none for trading; messages posted while it is down are not read (unless `telegram.backfill_days` is set) |
| Demo bot `po-demo` | systemd unit `po-demo.service` (user `po-demo`, ProtectSystem strict, writes only `data/`) | `/opt/po-demo` (code in `po_demo/`, `venv/`) | none (outbound Pocket Option demo socket only) | ends any running ladder (`interrupted`, losses kept); scheduled ladders with entry still ahead are re-armed |
| Dashboard `frontend` | Coolify app `i36rwmhgfuzqgpg4ig6sdhth`, container `frontend-i36rwm...` | built from `compose.coolify.yml`, branch `main` | `127.0.0.1:9501` (host nginx vhost `binary.snadstudio.com` + certbot proxies to it) | site down ~1 min |
| Dashboard `backend` | same app, container `backend-i36rwm...` (uid 10001) | reads `/opt/po-demo/data` and `/opt/binary-signals/data` read-only | internal 8000 | site API down ~1 min; runs `alembic upgrade head` on start |
| Dashboard `bot-api` | same app, container `bot-api-i36rwm...` | internal bot API (`/internal/*` only) | `127.0.0.1:9502` | bots and recorder in dashboard mode keep their cached config for that minute |
| Dashboard `postgres` | same app, container `postgres-i36rwm...`, volume `bsdash-pg` | users, accounts, channels, money, controls, tokens (hashed), status | internal 5432 | everything above waits for it |
| Deriv demo | `deriv-demo.service`, stopped and disabled since 2026-11-30 | `/opt/deriv-demo` | none | n/a |

Cron: `/etc/cron.d/binary-signals-report` holds the 07:00 report line, commented out (Snad retired the report; the
Analytics page replaces it). The wrappers are in `archive/daily-report/` in the repo.

## 2. Files: config, data, secrets (paths only)

Recorder (`/opt/binary-signals`):
- `config.yaml`: channels (file mode), parser, prices, ledger; `channels_source` and `dashboard:` (Epic 9).
- `data/signals.db` (WAL; read by po-demo and the dashboard, read-only), `data/events.jsonl`, `data/service.log`,
  `data/dashboard_channels.json` (dashboard mode cache).
- `secrets/telegram.json`, `secrets/binary_signals.session` (Snad's Telethon session; dir 0700), and
  `secrets/recorder_token` (Epic 9, 0400 root).

Demo bot (`/opt/po-demo`):
- `config.json` (root 644): `channels`, money keys, `settings_source`, `dashboard_account_id`, `bot_mode`,
  `session_source`.
- `data/po_demo.db` (WAL, legacy account 1), `data/accounts/<id>/po_demo.db` (supervisor workers),
  `data/dashboard_config.json` (and per account) = last good dashboard config, `data/HALT` (demo lock; Snad removes
  it, or the dashboard's 2FA-confirmed clear request in dashboard mode).
- `secrets/ssid` (session frame, 400 po-demo), `secrets/dashboard_token` (bot token, phase A),
  `secrets/supervisor_token` (phase B). Dir 0700 po-demo.

Dashboard:
- `/root/.hermes/secrets/bsdash_secret_key` (DASHBOARD_SECRET_KEY: encrypts 2FA seeds and PO sessions; losing it
  means every user re-enrols 2FA and re-pastes every session), `/root/.hermes/secrets/bsdash_pg_password`. Both are
  set in Coolify's env for the app.
- `/root/ROLLBACK_bsdash.md`: how to stop or remove the app, nginx vhost and certificate.
- Tokens on the bot API are stored as SHA-256 only: `bot_tokens` (`bsb_`), `supervisor_tokens` (`bss_`),
  `worker_tokens` (`bsw_`, in memory of the supervisor only), `recorder_tokens` (`bsr_`). The CLI prints a token once
  on stdout; always redirect it straight into the secrets file.

## 3. Backups

- Before any change: `mkdir -p /root/backups/<change>-$(date -u +%Y%m%d-%H%M)` and copy the files you change there.
- SQLite (WAL): always `sqlite3 -readonly <db> ".backup '<dest>'"`, never `cp` (a plain copy misses recent rows).
  po-demo: every `po_demo.db` under `data/`. Recorder: `data/signals.db`.
- Dashboard Postgres:
  `docker exec $(docker ps -q -f name=postgres-i36rwm) pg_dump -U bsdash -Fc bsdash > /root/backups/bsdash-$(date -u +%Y%m%d-%H%M).dump`
  (mode 600). Restore into a stopped app only:
  `docker exec -i <postgres> pg_restore -U bsdash -d bsdash --clean --if-exists < <dump>`.
- Keep `bsdash_secret_key` with the dump: a dump without its key cannot decrypt 2FA seeds or sessions.

## 4. When a restart is safe

- **po-demo**: only when no ladder is `scheduled` or `running` in any of its databases. Check:
  `for d in /opt/po-demo/data/po_demo.db /opt/po-demo/data/accounts/*/po_demo.db; do [ -f "$d" ] && sqlite3 -readonly "$d" "select status, count(*) from ladders where status in ('scheduled','running') group by status"; done`
  A ladder whose note starts `holding at level` waits for the payout to come back to the hold limit (70%) and can
  hold for up to `hold_max_s` (24 h). A restart ends it as `interrupted` with its losses, so wait (the Live page shows
  how long it has held). Restart mid-ladder only when Snad says so, and report that ladder's P&L.
- **Recorder**: any time; it places no trades. A restart only drops Telegram messages posted during the minute it is
  down (signals are rarely affected; po-demo just sees them later or not).
- **Dashboard**: any time. Bots in dashboard mode keep their cached config while the bot API is down (logged as
  `dashboard unreachable ... keeping config`).

## 5. Deploying each piece

### Dashboard (Coolify)
1. After Snad merges: confirm the merge commit on `origin/main`.
2. Back up Postgres (section 3).
3. Redeploy: Coolify API `POST /api/v1/deploy?uuid=i36rwmhgfuzqgpg4ig6sdhth` (token in Coolify, never printed), watch
   `application_deployment_queues` until `finished`.
4. Check: `/api/healthz` 200; `/api/summary` 401 signed out; `curl -s http://127.0.0.1:9502/internal/healthz` ok;
   `https://binary.snadstudio.com/internal/healthz` 404; `docker exec <backend> alembic current` shows the epic's
   head (Epic 9: `0009`); `/health` shows both data sources readable; po-demo and binary-signals logged no errors;
   `bot_status` has a fresh row per bot with `connected` and `demo_verified` true.

### Demo bot (po-demo)
Use the helper from a checkout of `main` on the server:
```
deploy/po_demo_deploy.sh --dry-run           # what would change, ladders now; changes nothing
deploy/po_demo_deploy.sh --max-wait 7200     # backup, wait for no ladder, rsync, restart, verify
```
It refuses code that does not compile with the live venv, backs up code, `config.json` and every `po_demo.db` into
`/root/backups/po-demo-deploy-<time>/`, waits for a gap (it prints which ladders hold and since when), rsyncs
`po_demo/` with `--delete` excluding `tests`, `__pycache__`, `*.pyc`, restarts the unit, and waits for `demo verified`
in the journal. Exit 2 = gave up waiting, nothing deployed; exit 3 = restarted but not verified, it prints the
rollback command. Config-only changes (`config.json`) need no code deploy: back up, edit, `po_demo.bot check` as
`po-demo`, then restart with the same gap rule.

### Recorder (binary-signals)
1. Confirm each live file still equals the repo base it was branched from
   (`git show <base>:recorder/<f> | diff -q - /opt/binary-signals/<f>`); stop if live drifted.
2. Back up the changed files to `/root/backups/<change>-<date>/`, write the new ones with
   `git show origin/main:recorder/<f> > /opt/binary-signals/<f>` (new files too: `bs/dashboard.py`,
   `bs/live_channels.py`), `py_compile` them with `/opt/binary-signals/venv/bin/python`. Never overwrite the live
   `config.yaml` from the repo: edit only the keys you change.
3. `systemctl restart binary-signals`, then check `systemctl is-active`, `tail data/service.log` (the `listening to N
   channels` line) and the `channels` table.

## 6. Switching each piece and back

### Recorder: file and dashboard (Epic 9)
To dashboard:
1. Dashboard deployed with migration `0009`. The Channels page holds the recorder's channels (imported with
   `import-channels` from a copy of the live `config.yaml`). Prove the export equals the live file inside the backend
   container: copy the live `config.yaml` in (`docker cp`, chmod 644, it holds only paths), build the export with
   `recorder_config.recorder_channels`, `yaml.safe_load` both and compare the `channels` lists; expect "identical,
   N channels" (plus any channel deliberately onboarding).
2. Create the token straight into the recorder's secrets, never printed:
   `( umask 077; docker exec $(docker ps -q -f name=backend-i36rwm) python -m app.cli recorder-token > /opt/binary-signals/secrets/recorder_token.tmp ) && [ -s /opt/binary-signals/secrets/recorder_token.tmp ] && mv /opt/binary-signals/secrets/recorder_token.tmp /opt/binary-signals/secrets/recorder_token && chmod 400 /opt/binary-signals/secrets/recorder_token && echo saved`
3. Dry check without touching the live mode: write a temp copy of `config.yaml` with `channels_source: dashboard`
   and `paths` pointing at a scratch dir, and run
   `cd /opt/binary-signals && BS_CONFIG=<tmp> venv/bin/python -c 'from bs.store import load_config; from bs import dashboard; c=load_config(); s=dashboard.ChannelSource(c); e=s.start(); print(s.source, s.version, len(e))'`
   It must print `dashboard <version> <N>`. Delete the temp files.
4. Back up `config.yaml`, set `channels_source: dashboard`, `systemctl restart binary-signals`. Check the log line
   `channels from the dashboard, version ...`, `listening to N channels`, and `events.jsonl` `service_start` with
   `channels_source: dashboard`.

Back to file: set `channels_source: file` (or delete the key) and restart. The `channels:` list in `config.yaml` is
used again exactly as before; add to it any channel that was added in the dashboard meanwhile. The cache file can stay.

### po-demo: file and dashboard settings (Epic 8 phase A)
To dashboard: account in the dashboard holds the bot's own session (fingerprints equal), channels and money imported,
account switched ON, `secrets/dashboard_token` created by Snad (`bot-token --account-id N`), dry check with a temp
`config.json` (`settings_source: dashboard`, `dashboard_account_id: N`) through `po_demo.bot check`, then add the two
keys to the live `config.json` and restart in a gap. Back: `"settings_source": "file"` and restart in a gap.

### po-demo: single and supervisor (Epic 8 phase B)
To supervisor: code deployed in single mode first (with a `.backup` of `po_demo.db`; afterwards row counts equal and
every row has `account_id` 1), `secrets/supervisor_token` created (`supervisor-token`, straight into the file),
`config.json.new` with `"bot_mode": "supervisor"` checked by `po_demo.bot check` as `po-demo`, then moved into place
and restarted in a gap. Back: `"bot_mode": "single"` (or remove the key) and restart in a gap. Other accounts' ladders
stop with the supervisor; their data stays in `data/accounts/<id>/`.

### po-demo: tournament dry run (docs/tournament-mode.md)
On: supervisor mode, dashboard at migration `0012`, a tournament account switched on in the dashboard (owner, 2FA,
typed name), then `"tournament_enabled": true` (optionally `"tournament_shadow_account_id": N`, a demo account) in
`config.json` and a restart in a gap. The worker holds no session and opens no Pocket Option socket. Off:
`"tournament_enabled": false` (or remove the key) and restart in a gap; its data stays in `data/accounts/<id>/`.
A tripped tournament guard writes `data/accounts/<id>/HALT`: check the REAL balance and trade history before
removing it by hand.

## 7. Rollback per epic

| Epic | What it changed on the server | Rollback |
|---|---|---|
| 1 Foundations | Coolify app, nginx vhost, certificate | `/root/ROLLBACK_bsdash.md` (stop app, remove vhost, delete cert). Bots unaffected. |
| 2 Users, 2FA | Postgres tables | redeploy the previous commit; `alembic downgrade` only with a dump taken first |
| 3 PO accounts | encrypted sessions in Postgres | same; the bot keeps `secrets/ssid` in file mode |
| 4 Channels | channel tables | same; recorder and bot keep their files in file mode |
| 5 Money | `money_settings` | same |
| 6 Live view | `bot_controls` | same; controls only act on a bot in dashboard mode |
| 7 Analytics | read-only page | redeploy the previous commit; the archived report wrappers can come back (`archive/daily-report/README.md`) |
| 8A Bot reads dashboard | po-demo `settings_source` | `"settings_source": "file"`, restart in a gap; revoke with `bot-token --account-id N --revoke` |
| 8B Workers | po-demo `bot_mode`, `account_id` column | `"bot_mode": "single"`, restart in a gap; the column stays (harmless); restore the pre-change `.backup` only if Snad asks |
| 9 Switch-over | recorder `channels_source`, `recorder_tokens` (0009), po-demo deploy helper (repo only) | `channels_source: file`, restart the recorder; `recorder-token --revoke`; dashboard: redeploy the previous commit, `alembic downgrade 0008` only after the recorder is back on file |
| Tournament dry run | `tournament_settings`, `po_accounts.kind` 16 chars, `bot_status.mode`/`tournament_guard` (0012); po-demo `tournament_enabled` | `"tournament_enabled": false`, restart in a gap; delete tournament accounts in the dashboard, then `alembic downgrade 0011` (refuses while one exists) |

Code rollback for a bot: restore `/root/backups/<change>/` (the deploy helper prints the exact rsync), restart in a
gap. Dashboard code rollback: redeploy the previous commit in Coolify; the database keeps the newer migration unless
you downgrade it (each migration's downgrade is tested up/down/up).

## 8. After every deploy, check

- `systemctl is-active po-demo binary-signals` (both `active`), no `Traceback` in `journalctl -u po-demo --since -10min`
  or `/opt/binary-signals/data/service.log`.
- po-demo: `demo verified` after the restart; `data/HALT` absent; Live page Bot link: connected, demo verified,
  applied version = newest, settings source as expected (`dashboard`, not `cache`).
- Recorder: `listening to N channels` with the expected N; in dashboard mode the source is `dashboard`; the next
  signal from each source lands in `messages` with `kind='signal'`.
- Dashboard: section 5 checks; the Live and Overview numbers match `sqlite3 -readonly` queries on the bot DB
  (running ladders, last finished, balance, today's P&L).

## 9. Known limits

- Pocket Option cannot close an open order early (no close/sell message in its protocol): the Live page's ladder
  controls cancel scheduled or holding ladders and stop a running one after its order in flight settles.
- Deploy order for flexible expiry (migration `0011`): po-demo first (its new code reads old and new dashboard
  payloads), then the dashboard. A dashboard deployed first sends `expiry_mode` and `ladder_controls`, which the old
  bot refuses as unknown keys: it keeps trading on its cached config until po-demo is deployed.

- A po-demo restart never resumes a ladder; held ladders can block a deploy for up to 24 h.
- Pocket Option allows one socket per session: never run a probe or a dashboard "Test connection" on the session a
  bot uses (the dashboard refuses while a bot reports connected on it).
- The recorder reads fixed UTC offsets only; IANA zones from the dashboard are sent as today's offset and change on
  their own after a daylight-saving switch (dashboard mode), but `config.yaml` (file mode) must be edited by hand.
- In dashboard mode a new channel is recorded from the moment it is added (no backfill), and the CLI report scripts
  still label channels from `config.yaml` and the `channels` table.
- The dashboard's Analytics replaces the 07:00 report; there are no push alerts yet (separate backlog item).
- Coolify redeploys take the bot API down for about a minute; bots ride it out on their caches.
