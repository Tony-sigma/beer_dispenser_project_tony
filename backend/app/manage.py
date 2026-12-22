"""Command-line card admin, handy over SSH on the Pi.

    cd backend
    python -m app.manage list
    python -m app.manage register 04A1B2C3 "Alice" --balance 500
    python -m app.manage topup 04A1B2C3 100
    python -m app.manage transactions
"""

from __future__ import annotations

import argparse
import sys
from decimal import Decimal, InvalidOperation

from .config import load_config
from .db import CardExists, Database, UnknownCard, normalize_uid


def to_cents(text: str) -> int:
    try:
        cents = Decimal(text) * 100
    except InvalidOperation:
        raise argparse.ArgumentTypeError(f"not an amount: {text!r}") from None
    if cents != cents.to_integral_value() or cents < 0:
        raise argparse.ArgumentTypeError(f"amount must be >= 0 with at most 2 decimals: {text!r}")
    return int(cents)


def uid_arg(text: str) -> str:
    try:
        return normalize_uid(text)
    except ValueError as e:
        raise argparse.ArgumentTypeError(str(e)) from None


def money(cents: int) -> str:
    return f"{cents / 100:.2f}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.manage", description="Card admin for testing.")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("list", help="show users, balances and cards")
    p = sub.add_parser("register", help="create a user with one card")
    p.add_argument("uid", type=uid_arg)
    p.add_argument("name")
    p.add_argument("--balance", type=to_cents, default=0, help="opening balance, e.g. 500 or 120.50")
    p = sub.add_parser("topup", help="add balance to the user of a card")
    p.add_argument("uid", type=uid_arg)
    p.add_argument("amount", type=to_cents)
    p = sub.add_parser("transactions", help="show the latest transactions")
    p.add_argument("--limit", type=int, default=20)
    args = parser.parse_args(argv)

    db = Database(load_config().db_path)
    try:
        if args.command == "list":
            for u in db.list_users():
                print(f"{u['id']:>3}  {u['name']:<20} {money(u['balance_cents']):>8}  {', '.join(u['cards'])}")
        elif args.command == "register":
            user = db.register_card(args.uid, args.name, args.balance)
            print(f"Registered {args.uid} for {user['name']}, balance {money(user['balance_cents'])}")
        elif args.command == "topup":
            if args.amount == 0:
                parser.error("amount must be greater than 0")
            txn = db.top_up(args.uid, args.amount)
            print(f"Added {money(args.amount)}, balance now {money(txn['balance_after_cents'])}")
        elif args.command == "transactions":
            for t in db.list_transactions(args.limit):
                print(
                    f"{t['id']:>4}  {t['created_at']}  {t['user_name']:<20} {t['kind']:<6}"
                    f" {money(t['amount_cents']):>8}  -> {money(t['balance_after_cents']):>8}"
                    f"  {t['beer_id'] or ''} {t['size_id'] or ''}"
                )
    except CardExists:
        print(f"Card {args.uid} is already registered.", file=sys.stderr)
        return 1
    except UnknownCard:
        print(f"Card {args.uid} is not registered.", file=sys.stderr)
        return 1
    finally:
        db.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
