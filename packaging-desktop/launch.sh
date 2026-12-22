#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
echo "Plainspoken · http://localhost:5000/start"
echo "Keep this window open. Press Ctrl+C to quit."
exec "./$(cat python-path)" run.py --no-overlay --no-tray --no-watcher
