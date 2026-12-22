"""FastAPI app: serves the front end, the API and the WebSocket."""

from __future__ import annotations

import asyncio
import json
import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .config import FRONTEND_DIR, Config, load_config
from .db import CardExists, Database, UnknownCard, normalize_uid
from .dispenser import Dispenser, FlowError, Hub
from .nfc import create_reader

log = logging.getLogger(__name__)


class PourRequest(BaseModel):
    session_id: str
    beer_id: str
    size_id: str


class SessionRequest(BaseModel):
    session_id: str


class TapRequest(BaseModel):
    uid: str


class RegisterCardRequest(BaseModel):
    uid: str
    name: str = Field(min_length=1, max_length=40)
    balance_cents: int = Field(default=0, ge=0, le=1_000_000)


class TopUpRequest(BaseModel):
    uid: str
    amount_cents: int = Field(gt=0, le=1_000_000)


class NoCacheStaticFiles(StaticFiles):
    """Make the kiosk browser revalidate files, so a deploy shows up on reload."""

    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        response.headers["Cache-Control"] = "no-cache"
        return response


def on_raspberry_pi() -> bool:
    try:
        return "Raspberry Pi" in Path("/proc/device-tree/model").read_text(errors="ignore")
    except OSError:
        return False


def _uid(raw: str) -> str:
    try:
        return normalize_uid(raw)
    except ValueError as e:
        raise FlowError("invalid_uid", str(e), 422) from None


def create_app(cfg: Config | None = None) -> FastAPI:
    cfg = cfg or load_config()
    db = Database(cfg.db_path)
    hub = Hub()
    dispenser = Dispenser(cfg, db, hub)
    reader = create_reader(cfg)
    on_pi = on_raspberry_pi()

    def reader_status() -> dict:
        status = reader.status()
        if cfg.mock and on_pi:
            # The usual reason "the reader does nothing" on the Pi.
            status["level"] = "warning"
            status["hint"] = (
                "This is a Raspberry Pi, but the app is in mock mode, so the RC522 is NOT being "
                f'read. To use it, put  [nfc]  mode = "real"  in {cfg.local_config_path} and run: '
                "sudo systemctl restart beer-dispenser"
            )
        return status

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if cfg.mock and cfg.seed_demo_cards and db.is_empty():
            db.seed_demo()
        if cfg.auto_register_cards:
            log.warning(
                "cards.auto_register is ON: any unknown card gets a balance of %.2f %s. Testing only.",
                cfg.auto_register_balance_cents / 100, cfg.currency_code,
            )
        log.info(
            "Settings read from: %s%s",
            " + ".join(cfg.config_files) or "built-in defaults",
            "" if len(cfg.config_files) > 1 else "  (no config.local.toml)",
        )
        reader.start(dispenser.on_card_tapped, dispenser.on_card_removed)
        if cfg.nfc_mode == "real":
            log.info(
                "CARD READER MODE: real (%s). Opening the reader; the result is logged next.",
                cfg.nfc_driver,
            )
        else:
            status = reader_status()
            log.log(
                logging.WARNING if status["level"] == "warning" else logging.INFO,
                "CARD READER MODE: %s. %s%s",
                cfg.nfc_mode, status["summary"], f" {status['hint']}" if status["hint"] else "",
            )
        if cfg.button:
            log.warning(
                "nfc.mode is 'button': no card is needed and every session starts with %.2f %s. "
                "Testing only.", cfg.button_balance_cents / 100, cfg.currency_code,
            )
        yield
        reader.stop()
        dispenser.shutdown()
        db.close()

    app = FastAPI(title="Beer dispenser pay-flow test", lifespan=lifespan)
    app.state.cfg, app.state.db, app.state.dispenser, app.state.reader = cfg, db, dispenser, reader

    @app.exception_handler(FlowError)
    async def flow_error(request, exc: FlowError):
        return JSONResponse(
            {"error": exc.code, "message": exc.message, **exc.extra}, status_code=exc.status
        )

    # All handlers are `async def` on purpose: they run on the event-loop
    # thread, the same one the Dispenser and the database connection live on.

    # -- kiosk API ----------------------------------------------------------

    @app.get("/api/state")
    async def get_state():
        return dispenser.snapshot()

    @app.post("/api/pour")
    async def pour(req: PourRequest):
        return dispenser.request_pour(req.session_id, req.beer_id, req.size_id)

    @app.post("/api/session/continue")
    async def continue_session(req: SessionRequest):
        return dispenser.continue_session(req.session_id)

    @app.post("/api/session/cancel")
    async def cancel(req: SessionRequest):
        return dispenser.cancel(req.session_id)

    @app.websocket("/ws")
    async def ws(websocket: WebSocket):
        await websocket.accept()
        queue = hub.subscribe()
        queue.put_nowait(dispenser.message())

        async def sender():
            while True:
                await websocket.send_json(await queue.get())

        send_task = asyncio.create_task(sender())
        try:
            while True:
                text = await websocket.receive_text()
                try:
                    message = json.loads(text)
                except ValueError:
                    continue
                if isinstance(message, dict) and message.get("type") == "activity":
                    dispenser.activity()
        except WebSocketDisconnect:
            pass
        finally:
            hub.unsubscribe(queue)
            send_task.cancel()

    # -- button mode: a button instead of a card (only exists in that mode) ---

    if cfg.button:

        @app.post("/api/session/start")
        async def start_without_card():
            return dispenser.start_without_card()

    # -- mock reader (only exists in mock mode) -----------------------------

    if cfg.mock:

        @app.post("/api/mock/tap")
        async def mock_tap(req: TapRequest):
            reader.tap(_uid(req.uid))
            return dispenser.snapshot()

        @app.post("/api/mock/remove")
        async def mock_remove():
            reader.remove()
            return dispenser.snapshot()

    # -- test admin: register cards, add balance ----------------------------

    if cfg.admin_enabled:

        @app.get("/api/admin/overview")
        async def admin_overview():
            return {
                "mode": cfg.nfc_mode,
                "reader": reader_status(),
                "config_files": cfg.config_files,
                "currency": {"symbol": cfg.currency_symbol, "code": cfg.currency_code},
                "last_seen_uid": dispenser.last_seen_uid,
                "users": db.list_users(),
                "transactions": db.list_transactions(20),
            }

        @app.post("/api/admin/cards")
        async def admin_register(req: RegisterCardRequest):
            uid = _uid(req.uid)
            try:
                user = db.register_card(uid, req.name.strip() or uid, req.balance_cents)
            except CardExists:
                raise FlowError("card_exists", f"Card {uid} is already registered.", 409) from None
            dispenser.refresh()
            return user

        @app.post("/api/admin/topup")
        async def admin_topup(req: TopUpRequest):
            uid = _uid(req.uid)
            try:
                txn = db.top_up(uid, req.amount_cents)
            except UnknownCard:
                raise FlowError("unknown_card", f"Card {uid} is not registered.", 404) from None
            dispenser.refresh()
            return txn

        @app.get("/admin")
        async def admin_page():
            return FileResponse(FRONTEND_DIR / "admin.html", headers={"Cache-Control": "no-cache"})

    # Everything else is the front end. Mounted last so /api and /ws win.
    app.mount("/", NoCacheStaticFiles(directory=FRONTEND_DIR, html=True), name="frontend")
    return app
