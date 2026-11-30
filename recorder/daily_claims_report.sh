#!/bin/bash
# Daily paper score of every recorded binary-signal channel (claims only, mostly OTC) + Deriv DEMO section
# -> Snad via the server Hermes bot. One compact block per channel; whole message kept under ~3,500 chars
# (Telegram limit 4,096).
cd /opt/binary-signals || exit 1
MAX=3500
MSG=$(
  echo "🧪 Binary signals - PAPER score per channel, last 14 days (channels' own claims, mostly OTC, unverifiable)"
  venv/bin/python claimed_strategy.py --days 14 --compact
  echo
  echo "Yesterday (channel time):"
  venv/bin/python day_loss_check.py --yesterday --days 3
  echo
  echo "Demo only: compare with your broker DEMO before any money. Details: report.py / claimed_strategy.py"
)
# Deriv DEMO section removed 2026-11-30: Snad stopped the Deriv bot (data kept in /opt/deriv-demo,
# old script in /root/backups/deriv-stop-20261130). Pocket Option demo section added 2026-11-30.
PO=$(/opt/po-demo/po_demo/daily_section.sh 2>&1)
OUT=$(printf '%s\n\n%s\n' "$MSG" "$PO")
OUT=${OUT:0:$MAX}
if [ -n "$DRY" ]; then printf '%s\n' "$OUT"; echo "[chars: ${#OUT}]"; exit 0; fi   # DRY=1 ./daily_claims_report.sh
printf '%s\n' "$OUT" | /usr/local/bin/ops send --to telegram:680974641
