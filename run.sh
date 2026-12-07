#!/usr/bin/env bash
# TotK Draw Distance & LOD Patcher - Linux launcher
# Runs the executable built by PyInstaller, falling back to the bundled Python if needed.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP="$HERE/TotK_DrawDistance_Patcher"

if [[ -x "$APP" ]]; then
  exec "$APP" "$@"
elif [[ -x "$HERE/python/bin/python" ]]; then
  exec "$HERE/python/bin/python" "$HERE/src/draw_distance.py" "$@"
elif command -v python3 >/dev/null 2>&1; then
  exec python3 "$HERE/src/draw_distance.py" "$@"
else
  echo "Unable to find a Python interpreter or the packaged executable." >&2
  exit 1
fi
