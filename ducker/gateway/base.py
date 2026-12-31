"""Shared account contract. No implicit default account and no automatic order retries."""
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
import os
import re
from uuid import uuid4

from ducker import Stock


def positive(quantity, price):
    if type(quantity) is not int or not 0 < quantity <= 2**31 - 1:
        raise ValueError("Expected a positive whole-share quantity")
    try:
        price = Decimal(str(price))
    except InvalidOperation:
        raise ValueError("Invalid limit price") from None
    if not price.is_finite() or not 0 < price < 10**10 or price.as_tuple().exponent < -8:
        raise ValueError("Invalid limit price or precision")
    return format(price, "f")


def identifier(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,32}", value):
        raise ValueError("Invalid order identifier")
    return value


@dataclass(frozen=True)
class LimitOrder:
    symbol: str
    side: str
    quantity: int
    price: str
    client_id: str = field(default_factory=lambda: uuid4().hex)

    def __post_init__(self):
        if self.side not in ("BUY", "SELL"):
            raise ValueError("Expected BUY or SELL")
        identifier(self.client_id)
        stock = Stock.parse(self.symbol)
        if self.symbol != stock.symbol:
            raise ValueError("Use a canonical exchange-qualified symbol")
        object.__setattr__(self, "price", positive(self.quantity, self.price))


class Gateway:
    def __init__(self, mode, account_id):
        if mode not in ("paper", "live"):
            raise ValueError("Expected paper or live")
        self._mode = mode
        self._account = str(account_id) if account_id is not None else ""

    @property
    def mode(self):
        return self._mode

    def _require_account(self):
        if not self._account or self._account not in {str(a["account_id"]) for a in self.accounts()}:
            raise ValueError("Select an authorized stock account for this environment")
        return self._account

    def _allow(self, confirm):
        if self.mode == "live":
            expected = self.broker + ":" + self._account
            if not self._account or confirm != "LIVE" or os.getenv("DUCKER_LIVE_ACCOUNT") != expected:
                raise PermissionError("Live writes disabled")
        elif confirm != "PAPER":
            raise PermissionError("Paper writes require explicit confirmation")

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()
