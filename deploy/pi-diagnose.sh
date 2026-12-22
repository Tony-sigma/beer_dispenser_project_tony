#!/usr/bin/env bash
# Run ON THE PI. Collects in one go everything needed to see why the card
# reader (or the app) is not working. It changes nothing.
#
#   bash ~/beer-dispenser/deploy/pi-diagnose.sh
#
# Copy the whole output when asking for help.
set -u

APP_DIR="$(cd "$(dirname "$0")/.." && pwd)"
SERVICE=beer-dispenser
PY="$APP_DIR/.venv/bin/python"
cd "$APP_DIR"

section() { printf '\n=== %s ===\n' "$1"; }

section "1. System"
cat /proc/device-tree/model 2>/dev/null | tr -d '\0'; echo
grep PRETTY_NAME /etc/os-release
echo "kernel $(uname -r), $(uname -m), $(python3 --version 2>&1)"

section "2. Which reader mode is configured"
ls -l config.toml config.local.toml 2>&1
if [ -f config.local.toml ]; then
  echo "--- config.local.toml (overrides config.toml on this machine):"
  cat config.local.toml
else
  echo "--- no config.local.toml: the app uses config.toml as copied from the laptop"
fi
echo "--- [nfc] section of config.toml:"
sed -n '/^\[nfc\]/,/^\[nfc\.rc522\]/p' config.toml | grep -v '^\[nfc\.rc522\]'
echo "--- mode the app will really use:"
(cd backend && "$PY" -c "
from app.config import load_config
c = load_config()
print('mode =', c.nfc_mode, '| driver =', c.nfc_driver, '| options =', c.nfc_driver_options)
print('auto_register =', c.auto_register_cards, '| settings read from:', ' + '.join(c.config_files))") 2>&1

section "3. The service, its user and groups"
echo "enabled: $(systemctl is-enabled $SERVICE 2>&1) | active: $(systemctl is-active $SERVICE 2>&1)"
systemctl show $SERVICE -p User -p SupplementaryGroups -p WorkingDirectory -p Environment 2>&1
grep -E "^(ExecStart|Private|Protect|Device)" /etc/systemd/system/$SERVICE.service 2>&1
SERVICE_USER="$(systemctl show $SERVICE -p User --value 2>/dev/null)"
echo "groups of user '${SERVICE_USER:-?}': $(id -nG "${SERVICE_USER:-nobody}" 2>&1)"
PID="$(systemctl show $SERVICE -p MainPID --value 2>/dev/null)"
if [ -n "$PID" ] && [ "$PID" != "0" ]; then
  echo "running process $PID: user $(ps -o user= -p "$PID"), groups $(ps -o supgrp= -p "$PID")"
  echo "working directory: $(readlink "/proc/$PID/cwd" 2>&1)"
else
  echo "the service has no running process"
fi

section "4. SPI and GPIO devices"
ls -l /dev/spidev* /dev/gpiochip* 2>&1
grep -E "^dtparam=spi" /boot/firmware/config.txt 2>/dev/null || echo "(no dtparam=spi line in /boot/firmware/config.txt)"

section "5. Reader libraries, in the app's own Python"
grep include-system-site-packages .venv/pyvenv.cfg 2>&1
"$PY" -c "
import importlib
for name in ('spidev', 'gpiozero', 'lgpio'):
    try:
        module = importlib.import_module(name)
        print(name, 'OK', getattr(module, '__version__', ''), getattr(module, '__file__', ''))
    except Exception as e:
        print(name, 'FAILED:', type(e).__name__, e)" 2>&1

section "6. Reader status, as reported by the running app"
PORT="$(cd backend && "$PY" -c "from app.config import load_config; print(load_config().port)" 2>/dev/null || echo 8000)"
curl --silent --max-time 5 "http://localhost:$PORT/api/admin/overview" | "$PY" -c '
import json, sys
try:
    data = json.load(sys.stdin)
except Exception as e:
    sys.exit("the app did not answer on this port: %s" % e)
print("mode:", data.get("mode"))
for key, value in (data.get("reader") or {"reader": "this version of the app reports no reader status"}).items():
    print("  %s: %s" % (key, value))' 2>&1

section "7. Last 80 lines of the app's log"
journalctl -u $SERVICE -n 80 --no-pager 2>&1 || sudo journalctl -u $SERVICE -n 80 --no-pager

echo
echo "=== end of report ==="
