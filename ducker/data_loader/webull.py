"""Webull HK stock feeds. Market windows are exchange-local, end exclusive."""
from datetime import datetime
import re

from .base import FIELDS, TableFeed
from .market import Stock
from .webull_client import connect, request


def category(stock):
    return {"SH": "CN", "SZ": "CN"}.get(stock.market, stock.market) + "_STOCK"


def local_time(value, stock):
    # Python 3.10 requires a colon in +0000 offsets.
    stamp = re.sub(r"([+-]\d\d)(\d\d)$", r"\1:\2", value.replace("Z", "+00:00"))
    time = datetime.fromisoformat(stamp)
    if time.tzinfo is None:
        raise ValueError("Missing Webull time zone")
    return time.astimezone(stock.zone)


class Webull(TableFeed):
    name = "webull"
    mode = "live"
    chunk_days = 3  # 3 * 390 < 1200 regular session bars
    end_label = False

    def __init__(self):
        self._api = None

    @property
    def api(self):
        if self._api is None:
            self._api = connect(self.mode)
        return self._api

    def rows(self, stock, start, end, interval):
        span = {"1m": "M1", "1d": "D"}[interval]
        limit = self.chunk_days if interval == "1m" else self.daily_chunk
        if not 0 < (end - start).days <= limit:
            raise ValueError("Use sync to chunk large ranges")
        payload = request(self.api.get_batch_history_bar, [stock.code], category(stock),
                          span, 1200, start_time=stock.midnight(start)*1000,
                          end_time=stock.midnight(end)*1000-1)
        for group in payload["result"]:
            if group["symbol"] != stock.code:
                raise ValueError("Webull symbol mismatch")
            for bar in group["result"]:
                t = local_time(bar["time"], stock)
                if start <= t.date() < end:
                    yield (t.isoformat(), *(bar[k] for k in FIELDS))

    def snapshot(self, symbol):
        stock = Stock.parse(symbol)
        return request(self.api.get_snapshot, [stock.code], category(stock))

    def book(self, symbol, depth=10):
        stock = Stock.parse(symbol)
        if type(depth) is not int or not 1 <= depth <= (50 if stock.market == "US" else 10):
            raise ValueError("Invalid order book depth")
        return request(self.api.get_quotes, stock.code, category(stock), depth)

    def ticks(self, symbol, count=100):
        if type(count) is not int or not 1 <= count <= 1000:
            raise ValueError("Invalid tick count")
        stock = Stock.parse(symbol)
        return request(self.api.get_tick, stock.code, category(stock), count)


class WebullSandbox(Webull):
    name = "webull_sandbox"
    mode = "paper"
