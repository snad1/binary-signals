#!/bin/bash
# Daily report: Pocket Option DEMO bot results, then each channel's own claims (paper, mostly OTC)
# -> Snad via the server Hermes bot. One compact block per channel; whole message kept under ~3,500 chars
# (Telegram limit 4,096).
cd /opt/binary-signals || exit 1
MAX=3500
# Snad 2026-12-01: plain report. The demo bot (real demo trades) comes first; the channels' own claims follow
# as a short appendix, without the PocketSignals block (that bot never posts results, so it is all X).
PO=$(/opt/po-demo/po_demo/daily_section.sh 2>&1)
CLAIMS=$(venv/bin/python claimed_strategy.py --days 14 --compact | awk '/^📡/{skip = /PocketSignals/} !skip' | grep -vE '^lv:|seq won')
YDAY=$(venv/bin/python day_loss_check.py --yesterday --days 3 | grep -v '^PocketSignals')
OUT=$(printf '%s\n\n%s\n%s\n\n%s\n%s\n\n%s\n' "$PO" \
  "📡 Channels' own claims, last 14 days (paper, unverified; 0 = direct win, 1-3 = Martingale level, X = no result)" \
  "$CLAIMS" "Yesterday as the channels posted it:" "$YDAY" "Demo only. No real money until the demo has run much longer.")
OUT=${OUT:0:$MAX}
if [ -n "$DRY" ]; then printf '%s\n' "$OUT"; echo "[chars: ${#OUT}]"; exit 0; fi   # DRY=1 ./daily_claims_report.sh
printf '%s\n' "$OUT" | /usr/local/bin/ops send --to telegram:680974641
