# Beer dispenser: NFC pay-flow test

A test of the touchscreen payment flow for a self-service beer dispenser:
tap an NFC card, see the balance, pick a pour size, pay, pour. There is no
valve hardware in this test; the pour is simulated.

- **Back end:** Python (FastAPI) with SQLite. Owns all pay logic.
- **Front end:** one plain HTML/CSS/JS page for an 800x480 touchscreen, shown
  in Chromium kiosk mode on a Raspberry Pi 3B+. No build step.
- **Mock mode (default):** a simulated NFC reader, so everything runs on a
  laptop without hardware.

> The kiosk screen in `frontend/` is a bare **placeholder** that only proves
> the flow works. The real screens are not designed yet.

## Run it on your Mac

You need Python 3.11 or newer (`brew install python`).

```bash
./run.sh
```

Then open <http://localhost:8000/admin>. That is the **test bench**: the kiosk
screen at its real 800x480 size on the left, and on the right buttons to tap
a simulated card, register cards and add balance.

Two demo cards are created on first start: Alice (20.00) and Bob (3.00, enough
for a small pour only).

| Try this | What should happen |
| --- | --- |
| Tap Alice's card, pick a size | Balance is deducted, pour fills up, "done", back to idle |
| Tap this UID (`DEADBEEF`) | "Unknown card" for a few seconds |
| Tap Bob's card, pick Large | "Not enough balance", session stays open |
| Tap a card, then Remove card | Session ends |
| Tap a card and wait 30 s | Session times out |

Run the tests:

```bash
.venv/bin/python -m pip install -r backend/requirements-dev.txt
```

```bash
cd backend && ../.venv/bin/python -m pytest
```

## Project layout

```
config.toml              all settings: mode, reader, prices, timeouts
run.sh                   start the back end locally
backend/
  app/
    main.py              FastAPI app: API routes, WebSocket, static files
    dispenser.py         the pay flow (state machine) and the simulated pour
    db.py                SQLite: users, cards, transactions
    config.py            loads config.toml
    manage.py            command-line card admin
    nfc/                 mock reader + real reader drivers
  tests/
frontend/
  index.html             kiosk screen (placeholder)
  js/backend.js          WebSocket/API client: keep this when designing screens
  js/app.js, css/        placeholder rendering
  admin.html, js/admin.js   test bench
deploy/                  scripts to install on the Pi
data/dispenser.db        the database (created on first start, not in git)
```

## How the pay flow works

The back end holds one state and pushes it to the page over a WebSocket
(`/ws`) every time it changes. The page only draws what it receives.

```
idle --tap known card--> ready --pour paid--> pouring --> done --> idle
idle --tap unknown card--> unknown_card --> idle
```

- **Money never leaves the back end.** The page sends "pour size X"; the back
  end checks the balance, deducts and records the transaction in one database
  transaction, then starts the pour. The balance cannot go below zero.
- The page is told which sizes are affordable so it can show that, but the
  back end checks again on every pour request.
- Each tap starts a session with a fresh id that the pour request must carry,
  so a stale screen cannot spend from the next person's card.
- Payment happens before the pour. Once paid, removing the card does not stop
  the pour. There is no refund logic for a failed pour yet; that belongs with
  the real valve hardware.

### API

| | |
| --- | --- |
| `GET /api/state` | current state |
| `WS /ws` | `{type: "state", event, state}` on every change; send `{"type": "activity"}` to restart the session timeout |
| `POST /api/pour` `{session_id, size_id}` | pay and pour. `402` insufficient balance, `409` no active session, `404` unknown size |
| `POST /api/session/cancel` `{session_id}` | end the session |
| `POST /api/mock/tap` `{uid}`, `POST /api/mock/remove` | simulated reader (mock mode only) |
| `GET /api/admin/overview`, `POST /api/admin/cards`, `POST /api/admin/topup` | test admin |

The state fields and event names are listed at the top of
`frontend/js/backend.js`.

## Registering cards and adding balance

**In the browser:** `/admin`. With a real reader, tap the new card first; its
UID appears under "Last card seen by the reader" with a Use button.

**On the command line** (e.g. over SSH on the Pi):

```bash
cd backend
../.venv/bin/python -m app.manage register 04A1B2C3 "Alice" --balance 20
../.venv/bin/python -m app.manage topup 04A1B2C3 5.50
../.venv/bin/python -m app.manage list
../.venv/bin/python -m app.manage transactions
```

The admin page and API have **no login**. That is fine for a bench test, not
for a public network. Turn them off with `[admin] enabled = false`.

## Settings

Everything is in `config.toml`: pour sizes and prices (in whole cents),
currency, session timeout, pour speed, reader settings.

To change settings on one machine only, create `config.local.toml` next to it
with just the values that differ. It is not in git and `deploy.sh` never
overwrites it. For example, on the Pi:

```toml
[nfc]
mode = "real"
driver = "pcsc"
```

## Real NFC reader

Set `mode = "real"` and pick a `driver`. **None of the three drivers has been
run against hardware yet**; expect to adjust the one you use.

| `driver` | Reader | Also needed on the Pi |
| --- | --- | --- |
| `pcsc` | USB readers that speak PC/SC, e.g. ACR122U | `sudo apt install pcscd python3-pyscard` |
| `pn532` | PN532 boards on SPI, I2C or UART | enable SPI/I2C in `sudo raspi-config` (Interface Options) |
| `rc522` | RC522 / MFRC522 boards on SPI | enable SPI in `sudo raspi-config` |

`deploy.sh` installs the Python package for the configured driver
(`backend/requirements-<driver>.txt`). Driver-specific settings are in the
`[nfc.<driver>]` sections of `config.toml`.

- ACR122U: Linux may claim the reader with its own NFC kernel driver, which
  hides it from pcscd. If no reader is found, blacklist the modules `pn533`,
  `pn533_usb` and `nfc`, then reboot.
- Cheap USB readers that "type" the UID like a keyboard are not PC/SC readers
  and need a different driver.
- If the reader cannot tell when a card leaves, or you want tap-and-go, set
  `[session] end_on_card_removal = false`; the session then ends by timeout.

To add another reader, subclass `PollingReader` in `backend/app/nfc/base.py`
(two methods: `open()` and `read_uid()`) and register it in
`backend/app/nfc/__init__.py`.

Reader errors show up in the back-end log:

```bash
journalctl -u beer-dispenser -f
```

## Install on the Raspberry Pi

These scripts have been checked for syntax but **not yet run on a Pi**.

Before the first deploy, on the Pi (Raspberry Pi OS with desktop):

1. Enable SSH, and make sure it boots to the desktop with auto-login
   (`sudo raspi-config` > System Options > Boot / Auto Login > Desktop Autologin).
2. Turn off screen blanking (`sudo raspi-config` > Display Options > Screen Blanking).

Then, from your Mac, in the project folder:

```bash
deploy/deploy.sh pi@raspberrypi.local
```

Use your Pi's user and address. This copies the project to `~/beer-dispenser`,
installs the Python packages, installs a systemd service that starts the back
end on boot, and adds a desktop autostart entry that opens Chromium in kiosk
mode. Reboot the Pi to see the kiosk:

```bash
ssh pi@raspberrypi.local sudo reboot
```

Run `deploy/deploy.sh` again after any change. The Pi's database and
`config.local.toml` are left alone.

Useful on the Pi:

```bash
sudo systemctl restart beer-dispenser
```

```bash
pkill -f beer-dispenser-kiosk
```

The first restarts the back end; the second closes the kiosk browser (it
comes back on the next boot, or run `deploy/kiosk.sh` from the desktop).

**Reaching the test bench on the Pi from your Mac.** The back end listens on
the Pi itself only. Either forward the port over SSH and open
<http://localhost:8000/admin> on the Mac:

```bash
ssh -L 8000:localhost:8000 pi@raspberrypi.local
```

or put `host = "0.0.0.0"` under `[server]` in the Pi's `config.local.toml` and
open `http://raspberrypi.local:8000/admin` (anyone on the network can then
reach the admin page).

**If Chromium does not start on boot:** the autostart entry is
`~/.config/autostart/beer-dispenser-kiosk.desktop`. If your desktop ignores
that folder, add this line to `~/.config/labwc/autostart` instead:

```
/home/pi/beer-dispenser/deploy/kiosk.sh &
```
