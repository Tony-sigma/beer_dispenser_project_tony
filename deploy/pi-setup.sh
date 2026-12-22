#!/usr/bin/env bash
# Runs ON THE PI (deploy.sh calls it). Installs dependencies, the back-end
# service, and the Chromium kiosk autostart. Safe to run repeatedly.
set -euo pipefail

APP_DIR="$(cd "$(dirname "$0")/.." && pwd)"
RUN_USER="$(id -un)"
cd "$APP_DIR"

echo "==> Python environment"
if [ ! -x .venv/bin/python ]; then
  # --system-site-packages: lets real-mode NFC drivers use Raspberry Pi OS
  # packages installed with apt (python3-pyscard, GPIO/SPI libraries).
  python3 -m venv --system-site-packages .venv
fi
.venv/bin/python -m pip install --quiet -r backend/requirements.txt

# In real mode, also install the Python package for the configured reader.
DRIVER="$(cd backend && ../.venv/bin/python -c \
  "from app.config import load_config; c = load_config(); print('' if c.mock else c.nfc_driver)")"
if [ -n "$DRIVER" ] && [ -f "backend/requirements-$DRIVER.txt" ]; then
  echo "==> NFC driver packages for '$DRIVER'"
  .venv/bin/python -m pip install --quiet -r "backend/requirements-$DRIVER.txt"
fi

echo "==> Back-end service (starts on boot)"
sed -e "s|@USER@|$RUN_USER|g" -e "s|@APP_DIR@|$APP_DIR|g" deploy/beer-dispenser.service |
  sudo tee /etc/systemd/system/beer-dispenser.service >/dev/null
sudo systemctl daemon-reload
sudo systemctl enable --quiet beer-dispenser.service
sudo systemctl restart beer-dispenser.service

echo "==> Kiosk autostart (Chromium opens when the desktop starts)"
chmod +x deploy/kiosk.sh
mkdir -p "$HOME/.config/autostart"
cat > "$HOME/.config/autostart/beer-dispenser-kiosk.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=Beer dispenser kiosk
Exec=$APP_DIR/deploy/kiosk.sh
X-GNOME-Autostart-enabled=true
EOF

sleep 2
if systemctl is-active --quiet beer-dispenser.service; then
  echo "Back end is running. Reboot the Pi to start the kiosk:  sudo reboot"
else
  echo "Back end failed to start. Check:  journalctl -u beer-dispenser -n 50" >&2
  exit 1
fi
