#!/usr/bin/env bash
# Safe po-demo deploy (Epic 9.4). Repo only: run it from a checkout on the server as root; it is not installed.
#
#   deploy/po_demo_deploy.sh --dry-run            show what would change and the ladder state; touches nothing
#   deploy/po_demo_deploy.sh [--max-wait 7200]    back up, wait for a gap with no ladder, rsync, restart, verify
#
# Steps: check the new code compiles with the live venv; back up code + config.json; wait until no ladder is
# scheduled or running in any po-demo database (data/po_demo.db and, in supervisor mode, data/accounts/*/po_demo.db);
# back up the databases with SQLite's backup API (read-only open); rsync the code with the standard excludes
# (tests, __pycache__, *.pyc); restart the unit; wait for "demo verified" in the journal since the restart.
#
# Why the wait: a restart ends a running ladder for good (status `interrupted`, its losses kept), and a ladder that
# holds for a low payout can hold up to hold_max_s (24 h). The script never restarts over one; it gives up after
# --max-wait and changes nothing.
#
# Exit: 0 deployed and verified (or dry run / nothing to deploy), 1 refused before any change, 2 gave up waiting
# (nothing changed), 3 restarted but not verified (rollback command printed).
#
# Overrides (tests use these): PO_ROOT (/opt/po-demo), SRC (<repo>/po_demo), BACKUP_ROOT (/root/backups),
# SERVICE (po-demo), SYSTEMCTL, JOURNALCTL, SQLITE3, POLL_S (10), VERIFY_S (180), PYTHON (<PO_ROOT>/venv/bin/python).
set -euo pipefail

HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
PO_ROOT=${PO_ROOT:-/opt/po-demo}
SRC=${SRC:-$(dirname "$HERE")/po_demo}
BACKUP_ROOT=${BACKUP_ROOT:-/root/backups}
SERVICE=${SERVICE:-po-demo}
SYSTEMCTL=${SYSTEMCTL:-systemctl}
JOURNALCTL=${JOURNALCTL:-journalctl}
SQLITE3=${SQLITE3:-sqlite3}
POLL_S=${POLL_S:-10}
VERIFY_S=${VERIFY_S:-180}
PYTHON=${PYTHON:-$PO_ROOT/venv/bin/python}
MAX_WAIT=7200
DRY=0
# --checksum: a same-size edit within the same second as the live file must still count as a change
# .venv/.pytest_cache/.ruff_cache: a checkout used for tests has these inside po_demo/, and they must never reach /opt.
RSYNC_EXCLUDES=(--checksum --exclude tests --exclude __pycache__ --exclude '*.pyc' --exclude .venv
                --exclude .pytest_cache --exclude .ruff_cache)

usage() { sed -n '2,24p' "$0" | sed 's/^# \{0,1\}//'; }

while [ $# -gt 0 ]; do
  case "$1" in
    --dry-run) DRY=1 ;;
    --max-wait) MAX_WAIT=${2:?--max-wait needs seconds}; shift ;;
    --max-wait=*) MAX_WAIT=${1#*=} ;;
    -h|--help) usage; exit 0 ;;
    *) echo "unknown option: $1" >&2; usage >&2; exit 1 ;;
  esac
  shift
done
case "$MAX_WAIT" in ''|*[!0-9]*) echo "--max-wait must be whole seconds" >&2; exit 1 ;; esac

say() { printf '%s %s\n' "$(date -u +%H:%M:%S)" "$*"; }
die() { say "REFUSED: $*" >&2; exit 1; }

# every po-demo database: the legacy one and the supervisor's per-account ones
dbs() {
  [ -f "$PO_ROOT/data/po_demo.db" ] && echo "$PO_ROOT/data/po_demo.db"
  for f in "$PO_ROOT"/data/accounts/*/po_demo.db; do [ -f "$f" ] && echo "$f"; done
  return 0
}

q() { "$SQLITE3" -readonly "$1" "$2"; }

# "<running> <held> <scheduled>" summed over every database
ladder_state() {
  local r=0 h=0 s=0 db a b c
  while read -r db; do
    [ -n "$db" ] || continue
    a=$(q "$db" "select count(*) from ladders where status='running'")
    b=$(q "$db" "select count(*) from ladders where status='running' and note like 'holding at level%'")
    c=$(q "$db" "select count(*) from ladders where status='scheduled'")
    r=$((r + a)); h=$((h + b)); s=$((s + c))
  done < <(dbs)
  echo "$r $h $s"
}

held_details() {
  local db
  while read -r db; do
    [ -n "$db" ] || continue
    q "$db" "select '  ladder ' || l.id || ' ' || coalesce(l.asset,'?') || ' ' || coalesce(l.direction,'') ||
      ': ' || l.note || ', holding since ' ||
      coalesce((select datetime(max(o.close_utc),'unixepoch') from orders o where o.ladder_id=l.id), '?') || ' UTC'
      from ladders l where l.status='running' and l.note like 'holding at level%'" 2>/dev/null || true
  done < <(dbs)
}

# ---------- preflight (no change) ----------
[ -f "$SRC/bot.py" ] || die "no po_demo source at $SRC"
[ -d "$PO_ROOT/po_demo" ] || die "no live code at $PO_ROOT/po_demo"
[ -x "$PYTHON" ] || die "no python at $PYTHON"
command -v rsync >/dev/null || die "rsync is not installed"
command -v "$SQLITE3" >/dev/null || die "sqlite3 is not installed"
[ -n "$(dbs)" ] || die "no po_demo.db under $PO_ROOT/data"
"$PYTHON" - "$SRC" <<'PY' || die "the new code does not compile with $PYTHON"
import pathlib, sys
for p in sorted(pathlib.Path(sys.argv[1]).glob("*.py")):
    compile(p.read_text(), str(p), "exec")
PY

CHANGES=$(rsync -a --delete --dry-run --itemize-changes "${RSYNC_EXCLUDES[@]}" "$SRC/" "$PO_ROOT/po_demo/")
read -r RUN HELD SCHED < <(ladder_state) || true
case "${RUN:-x}${HELD:-x}${SCHED:-x}" in *[!0-9]*) die "cannot read the ladders table of the po-demo databases" ;; esac
say "source $SRC -> $PO_ROOT/po_demo"
if [ -z "$CHANGES" ]; then
  say "nothing to deploy: the live code already equals the source"
  exit 0
fi
say "changes:"; printf '%s\n' "$CHANGES" | sed 's/^/  /'
say "ladders now: running $RUN (holding for payout $HELD), scheduled $SCHED"

STAMP=$(date -u +%Y%m%d-%H%M%S)
BK="$BACKUP_ROOT/po-demo-deploy-$STAMP"
if [ "$DRY" = 1 ]; then
  say "dry run: would back up to $BK, wait up to ${MAX_WAIT}s for no ladder, rsync, restart $SERVICE and check"
  say "dry run: nothing was changed"
  exit 0
fi

# ---------- back up code and config ----------
mkdir -p "$BK"
chmod 700 "$BK"
cp -a "$PO_ROOT/po_demo" "$BK/po_demo"
[ -f "$PO_ROOT/config.json" ] && cp -a "$PO_ROOT/config.json" "$BK/config.json"
say "backed up code and config to $BK"

# ---------- wait for a gap ----------
START=$(date +%s)
LAST=""
while :; do
  read -r RUN HELD SCHED < <(ladder_state) || true
  case "${RUN:-x}${HELD:-x}${SCHED:-x}" in
    *[!0-9]*) say "cannot read the ladders right now; checking again"; sleep "$POLL_S"; continue ;;
  esac
  if [ "$RUN" -eq 0 ] && [ "$SCHED" -eq 0 ]; then break; fi
  NOW_STATE="$RUN $HELD $SCHED"
  if [ "$NOW_STATE" != "$LAST" ]; then
    say "waiting: running $RUN, scheduled $SCHED"
    if [ "$HELD" -gt 0 ]; then
      say "$HELD ladder(s) are holding because the payout is under the hold limit. A held ladder can wait up to" \
          "hold_max_s (24 h) for the payout to come back; a restart now would end it with its losses."
      held_details
    fi
    LAST=$NOW_STATE
  fi
  if [ $(( $(date +%s) - START )) -ge "$MAX_WAIT" ]; then
    say "GAVE UP after ${MAX_WAIT}s: ladders still running $RUN (holding $HELD), scheduled $SCHED." \
        "Nothing was deployed or restarted. Run again later or with a longer --max-wait."
    exit 2
  fi
  sleep "$POLL_S"
done
say "no ladder scheduled or running"

# ---------- back up databases, deploy, restart ----------
while read -r db; do
  [ -n "$db" ] || continue
  rel=${db#"$PO_ROOT"/data/}
  mkdir -p "$BK/data/$(dirname "$rel")"
  "$SQLITE3" -readonly "$db" ".backup '$BK/data/$rel'"
done < <(dbs)
say "backed up databases to $BK/data"

rsync -a --delete "${RSYNC_EXCLUDES[@]}" --chmod=Du=rwx,Dgo=rx,Fu=rw,Fgo=r "$SRC/" "$PO_ROOT/po_demo/"
say "code synced"
T0=$(date +%s)
"$SYSTEMCTL" restart "$SERVICE"
say "restarted $SERVICE"

# ---------- verify ----------
ROLLBACK="rsync -a --delete $BK/po_demo/ $PO_ROOT/po_demo/ && cp -a $BK/config.json $PO_ROOT/config.json && $SYSTEMCTL restart $SERVICE"
while :; do
  LOG=$("$JOURNALCTL" -u "$SERVICE" --since "@$T0" -o cat --no-pager 2>/dev/null || true)
  if printf '%s\n' "$LOG" | grep -q "demo verified"; then
    if "$SYSTEMCTL" is-active --quiet "$SERVICE"; then
      say "OK: $SERVICE is active and logged 'demo verified' after the restart"
      printf '%s\n' "$LOG" | grep "demo verified" | tail -n 3 | sed 's/^/  /'
      say "backup kept in $BK"
      exit 0
    fi
  fi
  if printf '%s\n' "$LOG" | grep -qE "Traceback|HALT"; then
    say "PROBLEM: the log after the restart shows an error:"
    printf '%s\n' "$LOG" | grep -E "Traceback|HALT|Error" | tail -n 5 | sed 's/^/  /'
    break
  fi
  if [ $(( $(date +%s) - T0 )) -ge "$VERIFY_S" ]; then
    say "PROBLEM: no 'demo verified' within ${VERIFY_S}s"
    break
  fi
  sleep 2
done
say "not verified. Check: $JOURNALCTL -u $SERVICE --since @$T0"
say "rollback (only with no ladder running): $ROLLBACK"
exit 3
