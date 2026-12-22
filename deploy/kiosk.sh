#!/usr/bin/env bash
# Runs ON THE PI when the desktop starts: waits for the back end, then opens
# Chromium full-screen on the kiosk page. Quit with Alt+F4 (USB keyboard) or
# over SSH:  pkill -f beer-dispenser-kiosk
set -u

APP_DIR="$(cd "$(dirname "$0")/.." && pwd)"
PORT="$(cd "$APP_DIR/backend" && "$APP_DIR/.venv/bin/python" -c \
  "from app.config import load_config; print(load_config().port)" 2>/dev/null || echo 8000)"
URL="http://localhost:$PORT/?kiosk=1"

# Raspberry Pi OS calls the browser chromium (Trixie) or chromium-browser (Bookworm).
BROWSER="$(command -v chromium || command -v chromium-browser || true)"
if [ -z "$BROWSER" ]; then
  echo "Chromium not found. Install it:  sudo apt install chromium" >&2
  exit 1
fi

# Wait up to a minute for the back end.
for _ in $(seq 60); do
  curl --silent --output /dev/null "http://localhost:$PORT/api/state" && break
  sleep 1
done

exec "$BROWSER" \
  --kiosk \
  --user-data-dir="$HOME/.config/beer-dispenser-kiosk" \
  --no-first-run \
  --noerrdialogs \
  --disable-infobars \
  --disable-session-crashed-bubble \
  --disable-features=Translate \
  --disable-pinch \
  --overscroll-history-navigation=0 \
  --password-store=basic \
  --check-for-update-interval=31536000 \
  "$URL"
