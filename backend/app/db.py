"""SQLite storage: users, their cards, and the transaction ledger.

All money is stored as whole cents. A user's balance can never go below zero:
the charge is a single conditional UPDATE inside a transaction, backed by a
CHECK constraint on the column.
"""

from __future__ import annotations

import re
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id            INTEGER PRIMARY KEY,
    name          TEXT    NOT NULL,
    balance_cents INTEGER NOT NULL DEFAULT 0 CHECK (balance_cents >= 0),
    created_at    TEXT    NOT NULL
);
CREATE TABLE IF NOT EXISTS cards (
    uid        TEXT    PRIMARY KEY,
    user_id    INTEGER NOT NULL REFERENCES users(id),
    created_at TEXT    NOT NULL
);
CREATE TABLE IF NOT EXISTS transactions (
    id                  INTEGER PRIMARY KEY,
    user_id             INTEGER NOT NULL REFERENCES users(id),
    card_uid            TEXT,
    kind                TEXT    NOT NULL CHECK (kind IN ('topup', 'pour')),
    amount_cents        INTEGER NOT NULL,   -- signed: +topup, -pour
    balance_after_cents INTEGER NOT NULL,
    beer_id             TEXT,
    size_id             TEXT,
    volume_ml           INTEGER,
    created_at          TEXT    NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_transactions_user ON transactions(user_id);
"""

DEMO_CARDS = [
    ("04A1B2C3", "Alice", 50000),  # $500.00: plenty of balance
    ("04D4E5F6", "Bob", 5000),     # $50.00: enough for the cheapest glasses only
]


# Stands in for a card in button mode (nfc.mode = "button"), so the shared test
# user is found again after a restart. No real card has this UID.
BUTTON_USER_UID = "00000000"


class InsufficientBalance(Exception):
    def __init__(self, balance_cents: int):
        super().__init__("insufficient balance")
        self.balance_cents = balance_cents


class CardExists(Exception):
    pass


class UnknownCard(Exception):
    pass


def normalize_uid(raw: str) -> str:
    """'04:a1 b2-c3' -> '04A1B2C3'. Raises ValueError if it is not a plausible UID."""
    uid = re.sub(r"[\s:\-]", "", raw).upper()
    if not re.fullmatch(r"(?:[0-9A-F]{2}){2,10}", uid):
        raise ValueError("card UID must be 4 to 20 hex digits")
    return uid


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Database:
    def __init__(self, path: Path | str):
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        # isolation_level=None: we issue BEGIN/COMMIT ourselves (see _tx).
        # check_same_thread=False: the app only ever uses the connection from
        # the event-loop thread, but that is not the thread that creates it.
        self.conn = sqlite3.connect(str(path), isolation_level=None, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode = WAL")
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.execute("PRAGMA busy_timeout = 3000")
        self.conn.executescript(SCHEMA)
        # Databases created before beers existed lack this column.
        columns = {r["name"] for r in self.conn.execute("PRAGMA table_info(transactions)")}
        if "beer_id" not in columns:
            self.conn.execute("ALTER TABLE transactions ADD COLUMN beer_id TEXT")

    def close(self) -> None:
        self.conn.close()

    @contextmanager
    def _tx(self):
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            yield
            self.conn.execute("COMMIT")
        except BaseException:
            self.conn.execute("ROLLBACK")
            raise

    # -- reads -------------------------------------------------------------

    def get_user(self, user_id: int) -> dict | None:
        row = self.conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        return dict(row) if row else None

    def get_user_by_card(self, uid: str) -> dict | None:
        row = self.conn.execute(
            "SELECT u.* FROM users u JOIN cards c ON c.user_id = u.id WHERE c.uid = ?", (uid,)
        ).fetchone()
        return dict(row) if row else None

    def list_users(self) -> list[dict]:
        users = [dict(r) for r in self.conn.execute("SELECT * FROM users ORDER BY id")]
        for user in users:
            user["cards"] = [
                r["uid"]
                for r in self.conn.execute(
                    "SELECT uid FROM cards WHERE user_id = ? ORDER BY created_at, uid", (user["id"],)
                )
            ]
        return users

    def list_transactions(self, limit: int = 20) -> list[dict]:
        rows = self.conn.execute(
            "SELECT t.*, u.name AS user_name FROM transactions t JOIN users u ON u.id = t.user_id "
            "ORDER BY t.id DESC LIMIT ?",
            (limit,),
        )
        return [dict(r) for r in rows]

    def is_empty(self) -> bool:
        return self.conn.execute("SELECT 1 FROM users LIMIT 1").fetchone() is None

    # -- writes ------------------------------------------------------------

    def _insert_txn(
        self, user_id, card_uid, kind, amount_cents, beer_id=None, size_id=None, volume_ml=None
    ) -> dict:
        balance = self.conn.execute(
            "SELECT balance_cents FROM users WHERE id = ?", (user_id,)
        ).fetchone()["balance_cents"]
        cur = self.conn.execute(
            "INSERT INTO transactions (user_id, card_uid, kind, amount_cents, balance_after_cents,"
            " beer_id, size_id, volume_ml, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (user_id, card_uid, kind, amount_cents, balance, beer_id, size_id, volume_ml, _now()),
        )
        return {
            "id": cur.lastrowid,
            "user_id": user_id,
            "card_uid": card_uid,
            "kind": kind,
            "amount_cents": amount_cents,
            "balance_after_cents": balance,
            "beer_id": beer_id,
            "size_id": size_id,
            "volume_ml": volume_ml,
        }

    def register_card(self, uid: str, name: str, balance_cents: int = 0) -> dict:
        """Create a new user with one card. Any opening balance is logged as a top-up."""
        if balance_cents < 0:
            raise ValueError("balance must not be negative")
        with self._tx():
            if self.conn.execute("SELECT 1 FROM cards WHERE uid = ?", (uid,)).fetchone():
                raise CardExists(uid)
            cur = self.conn.execute(
                "INSERT INTO users (name, balance_cents, created_at) VALUES (?, ?, ?)",
                (name, balance_cents, _now()),
            )
            user_id = cur.lastrowid
            self.conn.execute(
                "INSERT INTO cards (uid, user_id, created_at) VALUES (?, ?, ?)", (uid, user_id, _now())
            )
            if balance_cents:
                self._insert_txn(user_id, uid, "topup", balance_cents)
        return self.get_user(user_id)

    def top_up(self, uid: str, amount_cents: int) -> dict:
        if amount_cents <= 0:
            raise ValueError("top-up amount must be positive")
        with self._tx():
            user = self.get_user_by_card(uid)
            if user is None:
                raise UnknownCard(uid)
            self.conn.execute(
                "UPDATE users SET balance_cents = balance_cents + ? WHERE id = ?",
                (amount_cents, user["id"]),
            )
            return self._insert_txn(user["id"], uid, "topup", amount_cents)

    def ensure_balance(self, uid: str, target_cents: int) -> dict:
        """Top the card's user up to target_cents if below it. Returns the user."""
        with self._tx():
            user = self.get_user_by_card(uid)
            if user is None:
                raise UnknownCard(uid)
            missing = target_cents - user["balance_cents"]
            if missing > 0:
                self.conn.execute(
                    "UPDATE users SET balance_cents = balance_cents + ? WHERE id = ?",
                    (missing, user["id"]),
                )
                self._insert_txn(user["id"], uid, "topup", missing)
        return self.get_user(user["id"])

    def charge(
        self, user_id: int, card_uid: str, price_cents: int, beer_id: str, size_id: str, volume_ml: int
    ) -> dict:
        """Deduct a pour and record it, atomically. Raises InsufficientBalance."""
        with self._tx():
            cur = self.conn.execute(
                "UPDATE users SET balance_cents = balance_cents - ? "
                "WHERE id = ? AND balance_cents >= ?",
                (price_cents, user_id, price_cents),
            )
            if cur.rowcount != 1:
                user = self.get_user(user_id)
                raise InsufficientBalance(user["balance_cents"] if user else 0)
            return self._insert_txn(
                user_id, card_uid, "pour", -price_cents, beer_id, size_id, volume_ml
            )

    def seed_demo(self) -> None:
        for uid, name, balance in DEMO_CARDS:
            self.register_card(uid, name, balance)
