# binary-signals

Snad's binary-options signal research. Demo accounts only; no real-money trading.

- `recorder/`: read-only Telegram recorder for 4 signal channels, SQLite store, daily 07:00 claims report.
  Live copy: `/opt/binary-signals` (service `binary-signals.service`).
- `deriv-demo/`: Deriv DEMO Martingale test bot. Stopped and disabled on 2026-11-30 at Snad's request; kept
  for reference. Live copy: `/opt/deriv-demo`.
- `po_demo/` (coming in a PR): Pocket Option DEMO bot.

Secrets (Telegram API keys and session, broker tokens, the Pocket Option SSID) live only in each service's
`secrets/` folder on the server (mode 0600) and are never committed. Data and logs are not committed either.
