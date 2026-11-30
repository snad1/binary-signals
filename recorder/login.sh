#!/usr/bin/env bash
# One-time Telegram login for the binary-signals recorder. Run by Snad himself:
#   ssh -t personal-vps /opt/binary-signals/login.sh          (add --list to list your channels)
# Asks for api_id / api_hash (from https://my.telegram.org -> API development tools) if not saved yet,
# then phone, login code and 2FA password. Nothing typed here is echoed back or logged.
set -euo pipefail
cd /opt/binary-signals
umask 077
mkdir -p secrets && chmod 700 secrets
SEC=secrets/telegram.json
if [[ ! -s $SEC ]]; then
  read -rp "api_id (number from my.telegram.org): " API_ID
  read -rsp "api_hash (hidden): " API_HASH; echo
  [[ $API_ID =~ ^[0-9]+$ ]] || { echo "api_id must be a number"; exit 1; }
  API_ID="$API_ID" API_HASH="$API_HASH" venv/bin/python -c 'import json,os;json.dump({"api_id":int(os.environ["API_ID"]),"api_hash":os.environ["API_HASH"]},open("secrets/telegram.json","w"))'
  chmod 600 $SEC
  echo "Saved $SEC (mode 600)."
fi
venv/bin/python login.py "$@"
chmod 600 secrets/*.session 2>/dev/null || true
echo "Done. Next: set telegram.channel in config.yaml, then: systemctl enable --now binary-signals"
