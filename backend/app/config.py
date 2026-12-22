"""Loads config.toml (plus optional config.local.toml) into one Config object."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[2]
FRONTEND_DIR = PROJECT_ROOT / "frontend"

NFC_MODES = ("mock", "real")
NFC_DRIVERS = ("pcsc", "pn532", "rc522")


class ConfigError(ValueError):
    pass


@dataclass(frozen=True)
class PourSize:
    id: str
    label: str
    volume_ml: int
    price_cents: int


@dataclass
class Config:
    host: str = "127.0.0.1"
    port: int = 8000

    nfc_mode: str = "mock"
    nfc_driver: str = "pcsc"
    nfc_poll_interval_s: float = 0.2
    nfc_removal_misses: int = 3
    nfc_driver_options: dict[str, Any] = field(default_factory=dict)

    session_timeout_s: float = 30
    end_on_card_removal: bool = True
    unknown_card_display_s: float = 5
    done_display_s: float = 5

    pour_ml_per_second: float = 100

    currency_symbol: str = "€"
    currency_code: str = "EUR"

    pour_sizes: list[PourSize] = field(default_factory=list)

    db_path: Path = PROJECT_ROOT / "data" / "dispenser.db"
    admin_enabled: bool = True
    seed_demo_cards: bool = True

    @property
    def mock(self) -> bool:
        return self.nfc_mode == "mock"

    def size_by_id(self, size_id: str) -> PourSize | None:
        return next((s for s in self.pour_sizes if s.id == size_id), None)

    def validate(self) -> None:
        if self.nfc_mode not in NFC_MODES:
            raise ConfigError(f"nfc.mode must be one of {NFC_MODES}, got {self.nfc_mode!r}")
        if self.nfc_mode == "real" and self.nfc_driver not in NFC_DRIVERS:
            raise ConfigError(f"nfc.driver must be one of {NFC_DRIVERS}, got {self.nfc_driver!r}")
        if not self.pour_sizes:
            raise ConfigError("at least one [[pour_sizes]] entry is required")
        ids = [s.id for s in self.pour_sizes]
        if len(set(ids)) != len(ids):
            raise ConfigError("pour size ids must be unique")
        for s in self.pour_sizes:
            if s.volume_ml <= 0 or s.price_cents < 0:
                raise ConfigError(f"pour size {s.id!r}: volume must be > 0 and price >= 0")
        if self.pour_ml_per_second <= 0:
            raise ConfigError("pour.ml_per_second must be > 0")


def _merge(base: dict, override: dict) -> dict:
    out = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _merge(out[key], value)
        else:
            out[key] = value  # lists (e.g. pour_sizes) are replaced as a whole
    return out


def _read(path: Path) -> dict:
    with path.open("rb") as f:
        return tomllib.load(f)


def load_config(path: Path | None = None) -> Config:
    path = path or PROJECT_ROOT / "config.toml"
    raw = _read(path)
    local = path.with_name("config.local.toml")
    if local.exists():
        raw = _merge(raw, _read(local))

    server = raw.get("server", {})
    nfc = raw.get("nfc", {})
    session = raw.get("session", {})
    currency = raw.get("currency", {})
    defaults = Config()

    driver = nfc.get("driver", defaults.nfc_driver)
    driver_options = nfc.get(driver, {})
    db_path = Path(raw.get("database", {}).get("path", "data/dispenser.db"))
    if not db_path.is_absolute():
        db_path = PROJECT_ROOT / db_path

    try:
        sizes = [
            PourSize(
                id=str(s["id"]),
                label=str(s.get("label", s["id"])),
                volume_ml=int(s["volume_ml"]),
                price_cents=int(s["price_cents"]),
            )
            for s in raw.get("pour_sizes", [])
        ]
    except KeyError as e:
        raise ConfigError(f"[[pour_sizes]] entry is missing {e}") from None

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
        pour_ml_per_second=float(raw.get("pour", {}).get("ml_per_second", defaults.pour_ml_per_second)),
        currency_symbol=currency.get("symbol", defaults.currency_symbol),
        currency_code=currency.get("code", defaults.currency_code),
        pour_sizes=sizes,
        db_path=db_path,
        admin_enabled=bool(raw.get("admin", {}).get("enabled", defaults.admin_enabled)),
        seed_demo_cards=bool(raw.get("mock", {}).get("seed_demo_cards", defaults.seed_demo_cards)),
    )
    cfg.validate()
    return cfg
