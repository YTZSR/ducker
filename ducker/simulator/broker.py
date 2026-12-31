"""Durable simulated accounts with a monotonic replay clock or delayed live feed."""
from contextlib import contextmanager
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import json
import math
import time

from ducker.data_loader.market import Stock
from ducker.data_loader.providers import MINUTE
from ducker.simulator.matching import ACTIVE, available, cents, match


def iso(ts):
    return datetime.fromtimestamp(ts, timezone.utc).isoformat()


def timestamp(text):
    t = datetime.fromisoformat(text.replace("Z", "+00:00"))
    if t.tzinfo is None or t.microsecond:
        raise ValueError("Use an offset and whole seconds, e.g. 2026-12-23T09:30+08:00")
    return int(t.timestamp())


def watched(a):
    return sorted({s for s,p in a["positions"].items() if p["qty"]} |
                  {o["symbol"] for o in a["orders"] if o["status"] in ACTIVE})


class Broker:
    def __init__(self, store):
        self.store = store
        self.db = store.db
        self.db.execute("""CREATE TABLE IF NOT EXISTS paper_accounts(
                            name TEXT PRIMARY KEY, state TEXT NOT NULL)""")

    def names(self):
        return [r[0] for r in self.db.execute("SELECT name FROM paper_accounts ORDER BY name")]

    def load(self, name):
        row = self.db.execute("SELECT state FROM paper_accounts WHERE name=?", (name,)).fetchone()
        if not row:
            raise ValueError("Unknown account")
        return json.loads(row[0])

    @contextmanager
    def edit(self, name):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            a = self.load(name)
            yield a
            self.db.execute("UPDATE paper_accounts SET state=? WHERE name=?", (json.dumps(a), name))

    def create(self, name, currency, cash, *, at=None, fee_bps=3, slip_bps=2, participation=0.05,
               source="yahoo"):
        if source not in MINUTE:
            raise ValueError("Unavailable minute feed")
        if not name.strip() or currency not in ("CNY","HKD","USD"):
            raise ValueError("Specify an account name and CNY, HKD or USD")
        if not (0 <= fee_bps < 10000 and 0 <= slip_bps < 10000 and 0 < participation <= 1
                and math.isfinite(float(cash)) and 0 < float(cash) <= 1e15 and cents(cash)>0):
            raise ValueError("Invalid deposit, cost or participation")
        now = int(time.time())
        if at is not None and (not isinstance(at, int) or at > now):
            raise ValueError("Invalid replay start")
        state = dict(name=name, source=source, currency=currency, initial=cents(cash), cash=cents(cash),
                     clock=at if at is not None else now, mode="live" if at is None else "replay",
                     fee_bps=fee_bps, slip_bps=slip_bps, participation=participation,
                     realized=0, fees=0, positions={}, orders=[], fills=[])
        with self.db:
            result = self.db.execute("INSERT OR IGNORE INTO paper_accounts VALUES (?,?)",
                                     (name, json.dumps(state)))
            if not result.rowcount:
                raise ValueError("Account already exists")

    def order(self, name, symbol, side, qty, *, limit=None, slices=1, lot=None):
        stock = Stock.parse(symbol)
        if lot is None:
            lot = 100 if stock.market in ("SH","SZ") else 1
        if (side not in ("BUY","SELL") or not all(type(i) is int and i>0 for i in (qty,lot,slices))
                or qty % lot or slices > qty//lot):
            raise ValueError("Check side, positive whole lots and number of slices")
        if limit is not None:
            try:
                price = Decimal(str(limit))
            except InvalidOperation as exc:
                raise ValueError("Invalid limit") from exc
            if not price.is_finite() or price <= 0 or price.as_tuple().exponent < -4:
                raise ValueError("Limit must be positive, up to 4 decimals")
        with self.edit(name) as a:
            if stock.currency != a["currency"]:
                raise ValueError("Account currency mismatch")
            live = a["mode"] == "live"
            submitted = math.ceil(time.time()) if live else a["clock"]
            day = stock.local(submitted).date().isoformat()
            if side == "SELL" and qty > available(a, stock.symbol, day):
                raise ValueError("Insufficient sellable shares (pending sells or T+1)")
            oid = len(a["orders"]) + 1
            a["orders"].append(dict(id=oid, symbol=stock.symbol, side=side, qty=qty,
                                    limit=str(limit) if limit is not None else None, lot=lot,
                                    filled=0, slices=slices, elapsed=0, status="OPEN",
                                    submitted=submitted, eligible=(submitted+59)//60*60))
            return oid

    def cancel(self, name, oid):
        with self.edit(name) as a:
            if not 1 <= oid <= len(a["orders"]) or a["orders"][oid-1]["status"] not in ACTIVE:
                raise ValueError("Order is not active")
            a["orders"][oid-1].update(status="CANCELLED", reason="user")

    def advance(self, name, until, *, live=False, symbols=None):
        with self.edit(name) as a:
            if live != (a["mode"] == "live"):
                raise ValueError("Use tick/watch for live accounts and step for replay accounts")
            if not isinstance(until, int) or not a["clock"] <= until <= int(time.time()):
                raise ValueError("Clock cannot move backward or into the future")
            current = watched(a)
            if symbols is not None and current != symbols:
                raise ValueError("Watchlist changed during sync. Retry tick")
            before = len(a["fills"])
            if current:
                placeholders = ",".join("?" for _ in current)
                query = f"""SELECT * FROM bars_1m WHERE source=?
                         AND symbol IN ({placeholders}) AND ts>=? AND ts<=? ORDER BY ts,symbol"""
                for bar in self.db.execute(query, (a.get("source","yahoo"),*current, a["clock"]//60*60, until-60)):
                    match(a, bar)
            a["clock"] = until
            return len(a["fills"]) - before

    def snapshot(self, name):
        a = self.load(name)
        result = dict(name=name, mode=a["mode"], source=a.get("source","yahoo"),
                      as_of=iso(a["clock"]), currency=a["currency"],
                      positions={}, orders=a["orders"], fills=a["fills"])
        equity = a["cash"]
        for symbol,p in a["positions"].items():
            if not p["qty"]:
                continue
            value = cents(Decimal(str(p["mark"]))*p["qty"])
            equity += value
            stock = Stock.parse(symbol)
            day = stock.local(a["clock"] if a["mode"]=="replay" else int(time.time())).date()
            result["positions"][symbol] = dict(qty=p["qty"], sellable=available(a,symbol,str(day)),
                avg_cost=round(p["cost"]/100/p["qty"], 5), mark=round(p["mark"],4),
                marked_at=iso(p["mark_ts"]), value=value/100, unrealized=(value-p["cost"])/100)
        for row in result["fills"]:
            row.update(ts=iso(row["ts"]), bar_ts=iso(row["bar_ts"]),
                       value=row["value"]/100, fee=row["fee"]/100)
        for row in result["orders"]:
            row.update(eligible=iso(row["eligible"]), submitted=iso(row["submitted"]))
        return dict(result, initial=a["initial"]/100, cash=a["cash"]/100,
                    equity=equity/100, pnl=(equity-a["initial"])/100,
                    realized=a["realized"]/100, fees=a["fees"]/100)
