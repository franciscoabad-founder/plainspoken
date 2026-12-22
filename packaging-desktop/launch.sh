#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
if [[ $(uname -s) == Linux ]]; then
  export LD_LIBRARY_PATH="$PWD/lib:${LD_LIBRARY_PATH:-}"
fi
exec "./$(cat python-path)" run.py --no-overlay --no-tray --no-watcher
