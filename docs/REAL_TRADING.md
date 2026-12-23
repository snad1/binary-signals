# Real-money trading (opt-in)

Real trading lets the Pocket Option bot place **real-money** orders on a REAL account. It is off for every
account until the owner switches it on. Once on, the account trades exactly like a demo account: same Money page
settings (Martingale depth, base stake, expiry, optional daily loss stop and profit target), every channel switched
on for it, and Reverse. **No limit is added by the code.** This was Snad's explicit decision.

## What keeps it from starting by accident

Real orders need all of these. If any one is missing or cannot be read, the bot places no real order:

1. `"real_trading_enabled": true` in the bot host's `config.json`. Default false. Only JSON `true` counts.
2. The account is kind REAL, switched on, has a session, and is not the legacy account.
3. The owner's opt-in is on. Switching it on needs the owner role, a fresh 2FA code (step-up), and the account
   name typed again. Each switch-on and switch-off is audited (`real_trading_on`, `real_trading_off`) and sends a
   Telegram alert.
4. The bot read that opt-in from the dashboard within the last 120 s. A missing, malformed or stale config means
   no order (fail closed).
5. Pocket Option confirms the account is real. The socket must be the real host `api-eu.po.market`, the saved
   session must say `isDemo 0`, and the server's own balance message on that connection must say `isDemo 0`. A
   DEMO balance on an account configured REAL writes a HALT file and the worker stops (manual clear only).
6. Each order frame is checked right before sending. Only `openOrder` with `isDemo 0` is allowed, for exactly
   the stake the bot authorised for that one order.

The demo bot is unchanged. Its demo lock (`po_demo/guard.py`) still refuses anything that is not demo. Real
accounts run in a separate worker, `po_demo/real.py`.

## Switching it off

- On the Accounts page, the owner clicks "Switch real trading off" and enters a 2FA code. Or the account's user or
  the owner flips the account's own on/off switch, which needs no code.
- The bot picks this up on its next config pull, within about 30 s. No new ladder starts. If a ladder is running,
  an order already open runs to its expiry (Pocket Option cannot cancel it), then no further level is placed and
  the ladder ends as `stopped_by_user` with its losses kept.
- Emergency: set `real_trading_enabled` to false in `config.json` on the bot host and restart the po_demo
  service. Real workers are then never started.

## Alerts

Telegram alerts go to the account's user and every owner, ignoring quiet hours and the hourly cap. They are sent
on:

- every opt-in on or off;
- every finished real ladder, with the final level, total staked, P&L and today's (UTC) real P&L.

## Risks in plain words

The demo data shows no proven edge. First entries win about 50%. At an 85 to 88% payout, a single trade needs
about 53% just to break even. Martingale does not change that. It trades many small wins for a rare large loss.

At a 50% win rate, a ladder that reaches MG L loses every level about 1 time in 2^(L+1):

| Martingale | full ladder lost | cost of that loss (base $1, 85% / 88% payout) | expected result per ladder (85% / 88%) |
|---|---|---|---|
| MG3 | 1 in 16 | $18.22 / $17.45 | -$0.34 / -$0.27 |
| MG5 | 1 in 64 | $89.50 / $82.78 | -$0.56 / -$0.43 |
| MG7 | 1 in 256 | $427.15 / $380.96 | -$0.82 / -$0.61 |

Costs scale with the base stake. At $2 base, an MG7 loss is about $760 to $850.

At 20 ladders a day, a full MG7 loss is expected about once every 13 days. The chance of at least one in 30 days
(600 ladders) is about 90%. One such loss wipes out roughly 430 to 500 ladder wins. On demo, M7 lost about $1,035
from 16 Dec.

Only put in money you can afford to lose completely. The Money page's optional daily loss stop works on real
accounts exactly as it does on demo.

## Deploy order

1. Back up the dashboard Postgres (`pg_dump`).
2. Deploy the dashboard. Its migration `0014` adds the `real_trading` table and `bot_status.real`. Downgrade:
   `alembic downgrade 0013`. Nobody is opted in after deploy.
3. Deploy po_demo: run `deploy/po_demo_deploy.sh --dry-run` first, then for real. With `real_trading_enabled`
   absent or false, nothing changes on the host.
4. When ready: set `"real_trading_enabled": true` in the bot host's `config.json` and restart po_demo. Then add or
   check the REAL account's session in the dashboard, set its Money page and channels, and opt in.
