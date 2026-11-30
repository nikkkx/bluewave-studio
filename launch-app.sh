#!/usr/bin/env bash
set -euo pipefail

APP_DIR="/home/nikk/.gemini/antigravity/scratch/bluewave-studio"
URL="http://127.0.0.1:8765"
LOG_FILE="${HOME}/.cache/bluewave-studio.log"

mkdir -p "${HOME}/.cache"

if ! curl -fsS "${URL}/api/health" >/dev/null 2>&1; then
  nohup python3 "${APP_DIR}/app.py" --no-browser --port 8765 >"${LOG_FILE}" 2>&1 &
  for _ in $(seq 1 30); do
    if curl -fsS "${URL}/api/health" >/dev/null 2>&1; then
      break
    fi
    sleep 0.15
  done
fi

if command -v chromium >/dev/null 2>&1; then
  exec chromium --app="${URL}" --class=BlueWaveStudio
elif command -v google-chrome >/dev/null 2>&1; then
  exec google-chrome --app="${URL}" --class=BlueWaveStudio
elif command -v brave >/dev/null 2>&1; then
  exec brave --app="${URL}" --class=BlueWaveStudio
else
  exec xdg-open "${URL}"
fi
