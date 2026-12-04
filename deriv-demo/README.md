# deriv-demo: Deriv DEMO binary-options test bot

Verifies Snad's channel idea with **real, broker-settled DEMO trades** on Deriv. Demo only.

## Arms ($1 base stake, Martingale up to 7 levels = up to 8 trades/sequence)
1. **mirror**: every new signal stored by the recorder (`/opt/binary-signals/data/signals.db`, table
   `signals`, read-only) whose pair has a direct Deriv FX symbol (`EUR/USD OTC` -> `frxEURUSD`) is
   traded in the same direction at the signal's entry time. Duration = shortest intraday Rise/Fall
   Deriv allows that is >= 5 min, read live from `contracts_for` (currently **15m** for FX) and
   recorded per sequence. Exotic/inverted pairs (USD/PKR, USD/VND, CAD/JPY, ZAR/USD...) are logged
   `no_equivalent`. Duplicate reposts are deduped by (asset, direction, entry time). Signals whose
   entry already passed are `late`; forex closed at weekends -> `market_closed`.
   **All recorder channels** are mirrored (table `channels` in the recorder DB gives label + max MG level);
   each mirror row / sequence is tagged `channel`, `chat_id`, `channel_max_mg`. The same trade posted by two
   channels (same asset/direction/entry) is traded once (first channel wins, `signal_dup` event). ~45 s
   before entry the signal is re-read; if the recorder moved its entry (recap re-post) → `entry_changed`,
   no trade.
2. **control**: every hour at :30 UTC, random CALL/PUT on `R_75`, 5 min. Measures the house edge.

Martingale stake at level k: `(lost_so_far + base*ratio)/ratio`, ratio = live proposal payout/stake - 1
(R_75 5m: 0.88 -> break-even win rate 53.2%; full 8-level ladder ~= $382). Next level is bought as
soon as the previous contract settles.

## Safety (hard-coded, `dd/guard.py`)
Before **every** buy: `balance` loginid must equal `DOT95309700`, REST `account_type` must be `demo`
and the WS gateway must be `/ws/demo`. Otherwise: no buy, `error` event, Telegram alert, `data/HALT`
written, process exits 3 (systemd will not restart; startup refuses while HALT exists).
The real account `ROT92986998` is never requested (OTP is only ever fetched for the demo id).

## Files
- `dd/` bot package (client, guard, mg, mapping, store, bot): `python -m dd.bot run|smoke|durations`
- `data/deriv_demo.db` (sequences, trades, mirror_signals), `data/events.jsonl`, `data/bot.log`
- `report.py`: per arm: sequences, wins per level 0..7, full losses, per-trade win rate + Wilson 95%
  vs break-even, net P&L, max drawdown, bankroll needed, longest losing run; mirror no-equivalent count.
  Mirror extras: one line per channel (signals seen/traded/late/no pair, won-level distribution, full
  losses, P&L, and the tally if each sequence had been capped at the channel's own max level), plus the
  **peak demo money at risk at once** across overlapping ladders (stakes of running sequences, and the
  worst case if all had gone to level 7).
- `daily_section.sh` (retired with the 07:00 report): now in `archive/daily-report/deriv_demo_daily_section.sh`.
- `tests/`: `venv/bin/python -m unittest discover -s tests -v`
- `secrets/` token (PAT) + app_id, root-only.

## Ops
`systemctl status deriv-demo`; smoke: `venv/bin/python -m dd.bot smoke --minutes 1`.
Restart mid-sequence: open contracts are settled, sequence marked `interrupted` (excluded from stats).
Service: Nice=10, CPUQuota=20%, MemoryMax=200M.
