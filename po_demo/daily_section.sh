#!/bin/bash
# Pocket Option DEMO section for the 07:00 report. Never fails the report it is appended to.
cd /opt/po-demo 2>/dev/null || exit 0
[ -x venv/bin/python ] || exit 0
nice -n 10 venv/bin/python -m po_demo.report --compact 2>&1 | head -c 1500
echo
