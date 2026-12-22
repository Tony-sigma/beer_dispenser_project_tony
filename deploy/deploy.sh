#!/usr/bin/env bash
# Copy the project to the Pi over SSH and (re)install it there.
#
#   deploy/deploy.sh pi@raspberrypi.local            # installs into ~/beer-dispenser
#   deploy/deploy.sh pi@192.168.1.50 some/other/dir  # path relative to the Pi user's home
#
# Safe to run again after every change. The Pi's database (data/) and its
# config.local.toml are never touched.
set -euo pipefail

TARGET="${1:?usage: deploy/deploy.sh user@host [remote_dir]}"
REMOTE_DIR="${2:-beer-dispenser}"
cd "$(dirname "$0")/.."

rsync -az --delete \
  --exclude '.git/' \
  --exclude '.venv/' \
  --exclude 'data/' \
  --exclude 'config.local.toml' \
  --exclude '__pycache__/' \
  --exclude '.pytest_cache/' \
  --exclude '.DS_Store' \
  --exclude '.lgd-nfy*' \
  ./ "$TARGET:$REMOTE_DIR/"

# -t: gives sudo a terminal in case the Pi asks for a password.
ssh -t "$TARGET" "bash '$REMOTE_DIR/deploy/pi-setup.sh'"
