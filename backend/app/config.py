"""Loads config.toml (plus optional config.local.toml) into one Config object."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[2]
FRONTEND_DIR = PROJECT_ROOT / "frontend"

NFC_MODES = ("mock", "real", "button")
NFC_DRIVERS = ("rc522",)


class ConfigError(ValueError):
    pass


@dataclass(frozen=True)
class GlassSize:
    id: str
    label: str
    volume_ml: int


@dataclass(frozen=True)
class Beer:
    id: str
    name: str
    prices_cents: dict[str, int]  # size id -> price
    style: str = ""
    description: str = ""
    color: str = "#F2A900"
    foam_color: str = "#FFF6DC"
    image: str = ""


@dataclass
class Config:
    host: str = "127.0.0.1"
    port: int = 8000

    nfc_mode: str = "mock"
    nfc_driver: str = "rc522"
    nfc_poll_interval_s: float = 0.2
    nfc_removal_misses: int = 3
    nfc_driver_options: dict[str, Any] = field(default_factory=dict)

    session_timeout_s: float = 30
    end_on_card_removal: bool = True
    unknown_card_display_s: float = 5
    done_display_s: float = 10

    pour_duration_s: float = 2

    currency_symbol: str = "$"
    currency_code: str = "MXN"

    # nfc.mode = "button": no reader; a button starts a session for a test user.
    button_balance_cents: int = 50000
    button_user_name: str = "Invitado"

    # Testing aid: give unknown cards a user and a starting balance.
    auto_register_cards: bool = False
    auto_register_balance_cents: int = 50000

    sizes: list[GlassSize] = field(default_factory=list)
    beers: list[Beer] = field(default_factory=list)

    db_path: Path = PROJECT_ROOT / "data" / "dispenser.db"
    admin_enabled: bool = True
    seed_demo_cards: bool = True

    # Where the settings came from, for the start-up log and the admin page.
    config_files: list[str] = field(default_factory=list)
    local_config_path: str = str(PROJECT_ROOT / "config.local.toml")

    @property
    def mock(self) -> bool:
        return self.nfc_mode == "mock"

    @property
    def button(self) -> bool:
        return self.nfc_mode == "button"

    def size_by_id(self, size_id: str) -> GlassSize | None:
        return next((s for s in self.sizes if s.id == size_id), None)

    def beer_by_id(self, beer_id: str) -> Beer | None:
        return next((b for b in self.beers if b.id == beer_id), None)

    def validate(self) -> None:
        if self.nfc_mode not in NFC_MODES:
            raise ConfigError(f"nfc.mode must be one of {NFC_MODES}, got {self.nfc_mode!r}")
        if self.nfc_mode == "real" and self.nfc_driver not in NFC_DRIVERS:
            raise ConfigError(f"nfc.driver must be one of {NFC_DRIVERS}, got {self.nfc_driver!r}")
        if not self.sizes:
            raise ConfigError("at least one [[sizes]] entry is required")
        if not self.beers:
            raise ConfigError("at least one [[beers]] entry is required")
        for kind, items in (("size", self.sizes), ("beer", self.beers)):
            ids = [item.id for item in items]
            if len(set(ids)) != len(ids):
                raise ConfigError(f"{kind} ids must be unique")
        for size in self.sizes:
            if size.volume_ml <= 0:
                raise ConfigError(f"size {size.id!r}: volume_ml must be > 0")
        for beer in self.beers:
            for size in self.sizes:
                price = beer.prices_cents.get(size.id)
                if not isinstance(price, int) or isinstance(price, bool) or price < 0:
                    raise ConfigError(
                        f"beer {beer.id!r}: prices_cents needs a whole number >= 0 for size {size.id!r}"
                    )
        for name, balance in (
            ("cards.auto_register_balance_cents", self.auto_register_balance_cents),
            ("button.balance_cents", self.button_balance_cents),
        ):
            if not isinstance(balance, int) or isinstance(balance, bool) or balance < 0:
                raise ConfigError(f"{name} must be a whole number >= 0")
        if self.pour_duration_s <= 0:
            raise ConfigError("pour.duration_s must be > 0")


def _merge(base: dict, override: dict) -> dict:
    out = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _merge(out[key], value)
        else:
            out[key] = value  # lists (sizes, beers) are replaced as a whole
    return out


def _read(path: Path) -> dict:
    with path.open("rb") as f:
        return tomllib.load(f)


def load_config(path: Path | None = None) -> Config:
    path = path or PROJECT_ROOT / "config.toml"
    raw = _read(path)
    config_files = [str(path)]
    local = path.with_name("config.local.toml")
    if local.exists():
        raw = _merge(raw, _read(local))
        config_files.append(str(local))

    server = raw.get("server", {})
    nfc = raw.get("nfc", {})
    session = raw.get("session", {})
    currency = raw.get("currency", {})
    cards = raw.get("cards", {})
    button = raw.get("button", {})
    defaults = Config()

    driver = nfc.get("driver", defaults.nfc_driver)
    driver_options = nfc.get(driver, {})
    db_path = Path(raw.get("database", {}).get("path", "data/dispenser.db"))
    if not db_path.is_absolute():
        db_path = PROJECT_ROOT / db_path

    try:
        sizes = [
            GlassSize(id=str(s["id"]), label=str(s.get("label", s["id"])), volume_ml=int(s["volume_ml"]))
            for s in raw.get("sizes", [])
        ]
        beers = [
            Beer(
                id=str(b["id"]),
                name=str(b.get("name", b["id"])),
                prices_cents=dict(b["prices_cents"]),
                style=str(b.get("style", "")),
                description=str(b.get("description", "")),
                color=str(b.get("color", Beer.color)),
                foam_color=str(b.get("foam_color", Beer.foam_color)),
                image=str(b.get("image", "")),
            )
            for b in raw.get("beers", [])
        ]
    except KeyError as e:
        raise ConfigError(f"a [[sizes]] or [[beers]] entry is missing {e}") from None

    cfg = Config(
        host=server.get("host", defaults.host),
        port=int(server.get("port", defaults.port)),
        nfc_mode=nfc.get("mode", defaults.nfc_mode),
        nfc_driver=driver,
        nfc_poll_interval_s=float(nfc.get("poll_interval_s", defaults.nfc_poll_interval_s)),
        nfc_removal_misses=max(1, int(nfc.get("removal_misses", defaults.nfc_removal_misses))),
        nfc_driver_options=driver_options if isinstance(driver_options, dict) else {},
        session_timeout_s=float(session.get("timeout_s", defaults.session_timeout_s)),
        end_on_card_removal=bool(session.get("end_on_card_removal", defaults.end_on_card_removal)),
        unknown_card_display_s=float(
            session.get("unknown_card_display_s", defaults.unknown_card_display_s)
        ),
        done_display_s=float(session.get("done_display_s", defaults.done_display_s)),
        pour_duration_s=float(raw.get("pour", {}).get("duration_s", defaults.pour_duration_s)),
        currency_symbol=currency.get("symbol", defaults.currency_symbol),
        currency_code=currency.get("code", defaults.currency_code),
        button_balance_cents=button.get("balance_cents", defaults.button_balance_cents),
        button_user_name=str(button.get("user_name", defaults.button_user_name)),
        auto_register_cards=bool(cards.get("auto_register", defaults.auto_register_cards)),
        auto_register_balance_cents=cards.get(
            "auto_register_balance_cents", defaults.auto_register_balance_cents
        ),
        sizes=sizes,
        beers=beers,
        db_path=db_path,
        admin_enabled=bool(raw.get("admin", {}).get("enabled", defaults.admin_enabled)),
        seed_demo_cards=bool(raw.get("mock", {}).get("seed_demo_cards", defaults.seed_demo_cards)),
        config_files=config_files,
        local_config_path=str(local),
    )
    cfg.validate()
    return cfg
