# binary-signals

Snad's binary-options signal research. Demo accounts only; no real-money trading.

- `recorder/`: read-only Telegram recorder for the signal channels, SQLite store, paper ledger. Reads its channel
  list from `config.yaml` or, opt-in, from the dashboard. Live copy: `/opt/binary-signals` (service
  `binary-signals.service`).
- `po_demo/`: Pocket Option DEMO bot (single account, or one worker per dashboard account). Live copy:
  `/opt/po-demo` (service `po-demo.service`).
- `dashboard/`: the web dashboard (Next.js + FastAPI + Postgres) at https://binary.snadstudio.com, deployed by
  Coolify from `compose.coolify.yml`.
- `deriv-demo/`: Deriv DEMO Martingale test bot. Stopped and disabled on 2026-11-30 at Snad's request; kept
  for reference. Live copy: `/opt/deriv-demo`.
- `deploy/`: `po_demo_deploy.sh`, the safe po-demo deploy (backup, wait for no ladder, rsync, restart, check).
- `archive/daily-report/`: the retired 07:00 Telegram report wrappers and how to bring them back.
- `docs/`: [OPERATIONS.md](docs/OPERATIONS.md) (runbook: services, ports, paths, deploys, switching, rollback) and the
  dashboard backlog.

Secrets (Telegram API keys and session, broker tokens, the Pocket Option SSID, dashboard tokens) live only in each
service's `secrets/` folder on the server (mode 0600 or 0400) and are never committed. Data and logs are not committed
either.
