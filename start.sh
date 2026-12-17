#!/bin/sh
# Only needed if Wispbyte lets you set a custom startup command.
# Normal setup: startup file = main.py (requirements.txt auto-installs).
set -e
cd "$(dirname "$0")"
python3 check_setup.py || true
exec python3 -u main.py
