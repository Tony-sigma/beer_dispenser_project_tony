# Beer dispenser: NFC pay-flow test

A test of the touchscreen payment flow for a self-service beer dispenser:
tap an NFC card, see the balance, pick a beer and a glass size, pay, pour.
There is no valve hardware in this test; the pour is simulated. The screens
are in Spanish.

- **Back end:** Python (FastAPI) with SQLite. Owns all pay logic.
- **Front end:** one plain HTML/CSS/JS page for an 800x480 touchscreen, shown
  in Chromium kiosk mode on a Raspberry Pi 3B+. No build step.
- **Mock mode (default):** a simulated NFC reader, so everything runs on a
  laptop without hardware.
- **Real mode:** the RC522 reader on the Pi.
- **Button mode:** no card at all; a Continuar button starts the session with
  a test balance.

## The screens

1. **Inicio:** the logo and a "Siguiente" button.
2. **Inserta tu tarjeta:** waits for the card (falls back to the logo after
   20 s). A card tapped on the logo screen also starts a session directly.
3. **Elige tu cerveza:** the balance and the beers.
4. **Beer detail:** picture of the beer, glass sizes with prices, and a big
   "Servir" button.
5. **Sirviendo:** the glass fills for about 2 seconds.
6. **¡Disfruta!:** the beer and millilitres, plus "¿Añadir otra?". Pressing it
   returns to the beer list in the same session; after 10 s without a touch
   the kiosk returns to the logo.

Also: "Tarjeta no reconocida" for an unregistered card (only when the
auto-register test setting is off, see below), glass sizes the
balance does not cover are greyed out with "Saldo insuficiente", and a short
message appears when the card is removed or the session times out.

## Run it on your Mac

You need Python 3.11 or newer (`brew install python`).

```bash
./run.sh
```

Then open <http://localhost:8000/admin>. That is the **test bench**: the kiosk
screen at its real 800x480 size on the left, and on the right buttons to tap
a simulated card, register cards and add balance.

Amounts are Mexican pesos, shown like `$500.00`. Two demo cards are created
on first start: Alice ($500.00) and Bob ($50.00, enough
for the two cheapest glasses only).

| Try this | What should happen |
| --- | --- |
| Tap Alice's card, pick a beer and a glass, Servir | Balance is deducted, the glass fills, "¡Disfruta!" |
| Press "¿Añadir otra?" | Back to the beer list with the new balance |
| Leave the end screen alone | Back to the logo after 10 s |
| Tap this UID (`DEADBEEF`) | A new "Test user BEEF" with $500.00 (auto-register is on); with it off, "Tarjeta no reconocida" |
| Tap Bob's card, open a beer | Glasses he cannot afford are greyed out |
| Tap a card, then Remove card | Session ends |
| Tap a card and wait 30 s | Session times out |

Run the tests:

```bash
.venv/bin/python -m pip install -r backend/requirements-dev.txt
```

```bash
cd backend && ../.venv/bin/python -m pytest
```

## Preview without a server

`demo/` builds a copy of the kiosk screens that runs in a browser with nothing
else: the real front end, with a script (`demo/fake-backend.js`) standing in
for the Python back end. It is for looking at the screens only. The kiosk on
the Pi never uses it, and it must be kept in step with
`backend/app/dispenser.py` by hand if the flow changes.

```bash
python3 demo/build.py
```

```bash
python3 -m http.server 8090 --directory demo/dist
```

Then open <http://localhost:8090>.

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
    nfc/                 mock reader and the RC522 driver
  check_rc522.py         wiring check: prints the UID of a tapped card
  tests/
frontend/
  index.html             the kiosk screens (Spanish)
  css/kiosk.css          their styling
  js/app.js              which screen to show, button handlers, Spanish texts
  js/backend.js          WebSocket/API client
  js/glass.js            the drawn beer glass and its fill animation
  img/logo.png           the logo
  fonts/                 Anton, the headline font (SIL Open Font License)
  admin.html, js/admin.js   test bench (English, for testing only)
deploy/                  scripts to install on the Pi, and pi-diagnose.sh
demo/                    browser-only preview of the screens (see above)
data/dispenser.db        the database (created on first start, not in git)
```

## How the pay flow works

The back end holds one state and pushes it to the page over a WebSocket
(`/ws`) every time it changes. The page only draws what it receives.

```
idle --tap known card--> ready --pour paid--> pouring --> done --> idle
                           ^                                |
                           +------- "add another" ----------+
idle --tap unknown card--> unknown_card --> idle
```

- **Money never leaves the back end.** The page sends "this beer, this glass";
  the back end looks up the price, checks the balance, deducts and records the
  transaction in one database transaction, then starts the pour. The balance
  cannot go below zero.
- The page is told which glasses are affordable so it can grey out the rest,
  but the back end checks again on every pour request.
- The logo and "insert card" screens, and moving between the beer list and a
  beer's detail, are plain navigation in the page. They involve no money.
- "Add another" needs the card to still be on the reader (unless
  `end_on_card_removal = false`).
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
| `POST /api/pour` `{session_id, beer_id, size_id}` | pay and pour. `402` insufficient balance, `409` no active session, `404` unknown beer or size |
| `POST /api/session/continue` `{session_id}` | "add another" on the end screen |
| `POST /api/session/start` | start a session without a card (button mode only) |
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
../.venv/bin/python -m app.manage register 04A1B2C3 "Alice" --balance 500
../.venv/bin/python -m app.manage topup 04A1B2C3 100
../.venv/bin/python -m app.manage list
../.venv/bin/python -m app.manage transactions
```

The admin page and API have **no login**. That is fine for a bench test, not
for a public network. Turn them off with `[admin] enabled = false`.

## Settings

Everything is in `config.toml`:

- `[[beers]]`: name, style, description, glass colour, and a price per glass
  size in centavos (`4500` is $45.00). To show a photo instead of the drawn glass, put the
  file in `frontend/img/` and set `image = "img/your-file.png"`.
- `[[sizes]]`: the glass sizes (250, 330 and 500 ml).
- `[session]`: inactivity timeout (30 s) and how long the end screen waits
  (`done_display_s`, 10 s).
- `[pour] duration_s`: length of the simulated pour (2 s).
- `[currency]`: symbol and code (`$`, `MXN`).
- `[cards]`: the auto-register test setting (next section).
- NFC reader settings.

To change the logo, replace `frontend/img/logo.png`. The Spanish texts are in
`frontend/index.html` and at the top of `frontend/js/app.js`.

To change settings on one machine only, create `config.local.toml` next to it
with just the values that differ. It is not in git and `deploy.sh` never
overwrites it. The Pi uses it to switch to the real card reader (see below).

## Version without a card (button mode)

A third mode needs no card and no reader. The second screen shows the test
balance and a **Continuar** button in place of "Inserta tu tarjeta"; pressing
it starts a session for one shared test user ("Invitado") with $500.00. From
there the flow is the same: beers, glass, Servir, end screen, "¿Añadir otra?".

Every press of Continuar tops that user back up to $500.00. "¿Añadir otra?"
stays in the same session, so the balance carries on from the last pour.

Switch it on in `config.toml`, or in `config.local.toml` on the machine where
you want it (on the Pi, that file may already say `mode = "real"`; change that
line), then restart the app:

```toml
[nfc]
mode = "button"
```

The balance and the user's name are in the `[button]` section. Set `mode`
back to `"mock"` or `"real"` to use cards again. **Anyone at the screen gets
$500.00 of credit per press, so this is for testing only.**

## Auto-register cards (testing only)

While `[cards] auto_register = true` in `config.toml`, a card the system has
never seen is not rejected. It gets a user named "Test user" plus the last 4
characters of its UID, a starting balance of
`auto_register_balance_cents` (50000 = $500.00), and the kiosk goes straight
to the balance screen. The starting balance is recorded as a top-up.

A card that is already registered is never changed: it keeps its name and its
current balance, however often it is tapped.

**This hands free credit to any NFC card, so it is for testing only.** To go
back to "Tarjeta no reconocida" for unknown cards:

```toml
[cards]
auto_register = false
```

Put that in `config.toml`, or in the Pi's `config.local.toml` to change it on
the Pi only, then restart the app. Users created while it was on stay
registered.

## Real NFC reader (RC522)

The reader is an RC522 (MFRC522) board on the Pi's SPI0 bus.

| RC522 pin | Pi GPIO | Pi header pin |
| --- | --- | --- |
| SDA | GPIO8 (CE0) | 24 |
| SCK | GPIO11 | 23 |
| MOSI | GPIO10 | 19 |
| MISO | GPIO9 | 21 |
| RST | GPIO25 | 22 |
| 3.3V | 3V3 (never 5 V) | 1 or 17 |
| GND | ground | 6 (or any ground) |
| IRQ | not connected | |

**Libraries.** The driver (`backend/app/nfc/mfrc522.py` and `rc522.py`) talks
to the chip directly through `spidev` and drives the RST pin with `gpiozero`.
Both ship with Raspberry Pi OS. On Trixie, gpiozero uses its `lgpio` back end,
which goes through the kernel's GPIO character device. The old `RPi.GPIO`
library and the `mfrc522` pip package (which depends on it) are not used.

**The driver has passed tests against a simulated chip only. It has not yet
read a real card.** Do step 2 below before anything else.

### 1. Enable SPI on the Pi (once)

```bash
sudo raspi-config nonint do_spi 0 && sudo reboot
```

### 2. Check the wiring

On the Pi, in the project folder (after a first `deploy/deploy.sh`):

```bash
python3 backend/check_rc522.py
```

It prints the chip version, then the UID of every card you hold on the reader:

```
RC522 wiring check
SPI bus 0, device 0, RST on GPIO25, 1000 kHz
GPIO library: gpiozero using LGPIOFactory
Chip answered: version 0x92 (MFRC522 v2.0)

Hold a card on the reader. Ctrl+C to quit.

Card  UID 04A1B2C3  (4 bytes)
Card removed
```

If something is wrong it says what to check (SPI not enabled, missing
packages, no answer from the chip). If the app is already running in real
mode, stop it first with `sudo systemctl stop beer-dispenser`: only one
program can hold the reader. Clone boards report other version numbers (for
example `0x82`); the version is only a label and every chip is driven the
same way.

### 3. Switch the app to the real reader

`config.toml` is shared with your Mac and says `mode = "mock"`, and
`deploy.sh` copies it to the Pi as it is. **So on its own, the Pi simulates
cards and never reads the RC522**, even when the wiring check works. The Pi's
own choice lives in `config.local.toml`, which `deploy.sh` never overwrites.

Running `deploy/deploy.sh` from your Mac takes care of it: the first time it
finds no `config.local.toml` on the Pi, it creates one with

```toml
[nfc]
mode = "real"
```

and it always ends by printing the mode in effect and the reader's status as
the running app reports it. To change the mode by hand, edit that file on the
Pi and restart:

```bash
sudo systemctl restart beer-dispenser
```

Your Mac keeps running in mock mode, because `config.local.toml` exists only
on the Pi.

### If the reader works in the check but not in the app

One command on the Pi collects everything (it changes nothing):

```bash
bash ~/beer-dispenser/deploy/pi-diagnose.sh
```

It shows the configured mode, the service's user and groups, the SPI and GPIO
devices, whether the app's Python can load the reader libraries, the reader
status from the running app, and the last log lines. Three other places say
the same thing:

- **The log.** At start-up the app logs `CARD READER MODE: ...`, then either
  `CARD READER READY: ...` or `CARD READER NOT WORKING (...)` with the reason
  and what to do. A lasting error is logged again every minute.

```bash
sudo journalctl -u beer-dispenser -n 50 --no-pager
```

- **The admin page.** A banner at the top of `/admin` shows which reader is
  running. It turns red if the real reader could not be opened, and amber if
  the app is in mock mode on a Raspberry Pi.
- **The end of `deploy.sh`'s output.**

The usual causes, in order: the app is still in mock mode (above); SPI is not
enabled; the wiring check is still running and holds the reader; the service
user is not in the `spi` and `gpio` groups (the service file now requests
both groups itself).

### 4. Register your cards

Real mode starts with no cards. While auto-register is on (see above) there
is nothing to do: the first tap creates a test user. With it off, tap a card
(the screen shows "Tarjeta no
reconocida"), open `/admin`, press **Use** next to "Last card seen by the
reader", give it a name and a balance, and register it.

### Notes

- Pins and SPI speed are in `[nfc.rc522]` in `config.toml`.
- Leave the card on the reader while choosing; taking it away ends the
  session. For tap-and-go, set `[session] end_on_card_removal = false`.
- With two cards on the reader at once, neither is read.
- Reader problems show up in the log: `journalctl -u beer-dispenser -f`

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
