#!/bin/bash
# Deriv DEMO test-bot section for the 07:00 Ghana combined report.
cd /opt/deriv-demo || exit 0
echo "🤖 Deriv DEMO real-settled test:"
nice -n 10 venv/bin/python report.py --short 2>&1 | head -40
