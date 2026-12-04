# Retired: the 07:00 Telegram report wrappers

Snad switched the daily Telegram report off (the cron line in `/etc/cron.d/binary-signals-report` is commented out
on the server, a copy is in `/root/backups/`). The dashboard's Analytics page shows the same numbers (Epic 7, tested
equal to `po_demo.report.plain()` and to the recorder's claims scripts). These shell wrappers only glued the pieces
together for cron and are kept here for reference; nothing runs them.

| file | was | what it did |
|---|---|---|
| `daily_claims_report.sh` | `recorder/daily_claims_report.sh` (live copy `/opt/binary-signals/daily_claims_report.sh`) | built the message: demo bot section, channels' claims, yesterday per channel; `DRY=1` printed it, else sent it with `ops send` |
| `po_demo_daily_section.sh` | `po_demo/daily_section.sh` (live `/opt/po-demo/po_demo/daily_section.sh`) | `python -m po_demo.report --compact`, cut to 1,500 chars |
| `deriv_demo_daily_section.sh` | `deriv-demo/daily_section.sh` | the retired Deriv bot's section |

The report code itself stays where it was, because the dashboard reuses it: `po_demo/report.py`,
`recorder/claimed_strategy.py`, `recorder/day_loss_check.py`, `recorder/bs/claims.py`, `recorder/report.py`.

Note: the next po-demo deploy with `deploy/po_demo_deploy.sh` (rsync `--delete`) removes the live
`/opt/po-demo/po_demo/daily_section.sh`, since it is no longer in `po_demo/`. The live recorder copy
`/opt/binary-signals/daily_claims_report.sh` is not touched by any deploy.

## Bringing the report back
1. Put the wrappers back where they were (from this folder, or from git history before the archive commit):
   `git mv archive/daily-report/po_demo_daily_section.sh po_demo/daily_section.sh` and
   `git mv archive/daily-report/daily_claims_report.sh recorder/daily_claims_report.sh`
   (or `git log --diff-filter=R --follow -- archive/daily-report/daily_claims_report.sh` to find the commit, then
   `git show <commit>^:recorder/daily_claims_report.sh`).
2. Deploy them as before (`/opt/po-demo/po_demo/daily_section.sh` executable, `/opt/binary-signals/daily_claims_report.sh`).
3. Preview with `DRY=1 /opt/binary-signals/daily_claims_report.sh` (prints, sends nothing, keep it under ~3,500 chars).
4. Uncomment the line in `/etc/cron.d/binary-signals-report`. Only when Snad asks for it.
