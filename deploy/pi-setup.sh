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
  # packages installed with apt (the SPI and GPIO libraries).
  python3 -m venv --system-site-packages .venv
fi
# A venv made some other way (e.g. by run.sh) hides the system packages.
sed -i 's/^include-system-site-packages = false/include-system-site-packages = true/' .venv/pyvenv.cfg
.venv/bin/python -m pip install --quiet -r backend/requirements.txt

config_mode() {  # the reader mode the app will really use: mock, real or button
  (cd backend && ../.venv/bin/python -c "from app.config import load_config; print(load_config().nfc_mode)")
}

echo "==> Card reader mode"
# config.toml is shared with the laptop and says "mock" there. deploy.sh copies
# it as it is, so on its own it would leave the Pi simulating cards and never
# reading the RC522. The Pi's own choice lives in config.local.toml, which
# deploy.sh never touches. Create it once, pointing at the real reader.
if [ ! -f config.local.toml ] && [ "$(config_mode)" = "mock" ] &&
   grep -qs "Raspberry Pi" /proc/device-tree/model; then
  cat > config.local.toml <<'TOML'
# Settings for this Raspberry Pi only. deploy.sh never overwrites this file.
# mode: "real" = the RC522 reader, "mock" = simulated cards from /admin,
#       "button" = no card, a Continuar button starts the session.
[nfc]
mode = "real"
TOML
  echo "Created config.local.toml with mode = \"real\" (this Pi now uses the RC522 reader)."
fi
MODE="$(config_mode)"
echo "Mode in effect: $MODE"
if [ "$MODE" = "mock" ]; then
  echo "NOTE: in mock mode the RC522 is NOT read. To use it, set mode = \"real\" in"
  echo "      $APP_DIR/config.local.toml and run this again."
fi

# Real reader: SPI and GPIO libraries come from Raspberry Pi OS, not from pip.
READER_PROBLEMS=0
if [ "$MODE" = "real" ]; then
  echo "==> RC522 reader: system packages and access"
  sudo apt-get install -y --no-install-recommends python3-spidev python3-gpiozero python3-lgpio
  if ! .venv/bin/python -c "import spidev, gpiozero, lgpio" 2>/dev/null; then
    echo "PROBLEM: the app's Python cannot import spidev, gpiozero and lgpio:" >&2
    .venv/bin/python -c "import spidev, gpiozero, lgpio" 2>&1 | tail -1 >&2
    READER_PROBLEMS=1
  fi
  if [ ! -e /dev/spidev0.0 ]; then
    echo "PROBLEM: SPI is not enabled, so the reader cannot work yet. Enable it and reboot:" >&2
    echo "  sudo raspi-config nonint do_spi 0 && sudo reboot" >&2
    READER_PROBLEMS=1
  fi
fi

# Give the service the groups that own the SPI and GPIO devices, where they exist.
SERVICE_GROUPS=""
for group in spi gpio; do
  if getent group "$group" >/dev/null; then SERVICE_GROUPS="$SERVICE_GROUPS $group"; fi
done
GROUPS_LINE=""
if [ -n "$SERVICE_GROUPS" ]; then GROUPS_LINE="SupplementaryGroups=${SERVICE_GROUPS# }"; fi

echo "==> Back-end service (starts on boot)"
sed -e "s|@USER@|$RUN_USER|g" -e "s|@APP_DIR@|$APP_DIR|g" \
    -e "s|@SUPPLEMENTARY_GROUPS@|$GROUPS_LINE|g" deploy/beer-dispenser.service |
  sudo tee /etc/systemd/system/beer-dispenser.service >/dev/null
sudo systemctl daemon-reload
sudo systemctl enable --quiet beer-dispenser.service
sudo systemctl restart beer-dispenser.service

echo "==> Kiosk autostart (Chromium opens when the desktop starts)"
chmod +x deploy/kiosk.sh deploy/pi-diagnose.sh
mkdir -p "$HOME/.config/autostart"
cat > "$HOME/.config/autostart/beer-dispenser-kiosk.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=Beer dispenser kiosk
Exec=$APP_DIR/deploy/kiosk.sh
X-GNOME-Autostart-enabled=true
EOF

sleep 4
if ! systemctl is-active --quiet beer-dispenser.service; then
  echo "Back end failed to start. Run:  bash $APP_DIR/deploy/pi-diagnose.sh" >&2
  exit 1
fi

echo "==> Card reader, as reported by the running app"
PORT="$(cd backend && ../.venv/bin/python -c "from app.config import load_config; print(load_config().port)")"
curl --silent --max-time 5 "http://localhost:$PORT/api/admin/overview" | .venv/bin/python -c '
import json, sys
try:
    reader = json.load(sys.stdin)["reader"]
except Exception:
    sys.exit("(could not ask the app; the admin API may be switched off)")
print(reader["level"].upper() + ":", reader["summary"])
for key in ("error", "hint"):
    if reader.get(key):
        print("  " + key + ":", reader[key])
' || true
if [ "$READER_PROBLEMS" = "1" ]; then
  echo "Fix the PROBLEM lines above, then run this again." >&2
fi
echo "Back end is running. If the kiosk is not on screen yet, reboot:  sudo reboot"
echo "For a full report at any time:  bash $APP_DIR/deploy/pi-diagnose.sh"
