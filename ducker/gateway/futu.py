"""OpenD securities. Use the matching market and the explicitly selected account."""
from contextlib import contextmanager
import os

from ducker import Stock
from ducker.data_loader.providers import Futu
from .base import Gateway, identifier, positive


def checked(result):
    code, data = result
    if code != 0:
        raise RuntimeError("OpenD rejected the request. Check permissions, market and OpenD status.")
    return data.to_dict("records") if hasattr(data, "to_dict") else data


@contextmanager
def quotes():
    ft, ctx = Futu().connect()
    try:
        yield ft, ctx
    finally:
        ctx.close()


class FutuQuotes(Futu):
    def snapshot(self, symbol):
        code = Stock.parse(symbol).symbol
        with quotes() as (_, ctx):
            return checked(ctx.get_market_snapshot([code]))

    def _read(self, symbol, book, count):
        if type(count) is not int or not 1 <= count <= (60 if book else 1000):
            raise ValueError("Invalid book depth or tick count")
        code = Stock.parse(symbol).symbol
        with quotes() as (ft, ctx):
            kind = ft.SubType.ORDER_BOOK if book else ft.SubType.TICKER
            checked(ctx.subscribe([code], [kind], subscribe_push=False))
            read = ctx.get_order_book if book else ctx.get_rt_ticker
            return checked(read(code, num=count))

    def book(self, symbol, depth=10):
        return self._read(symbol, True, depth)

    def ticks(self, symbol, count=100):
        return self._read(symbol, False, count)


class FutuGateway(Gateway):
    broker = "futu"

    def __init__(self, mode="paper", account_id=None, market="US"):
        super().__init__(mode, account_id)
        if market not in ("US", "HK", "CN"):
            raise ValueError("Expected US, HK or CN")
        self.market = market
        self._ctx = None

    @property
    def _env(self):
        return "SIMULATE" if self.mode == "paper" else "REAL"

    @property
    def venue(self):
        return "HKCC" if self.market == "CN" and self.mode == "live" else self.market

    @property
    def ctx(self):
        if self._ctx is None:
            # The quote handshake fails fast if OpenD hasn't been started or signed in.
            with quotes() as (ft, _):
                self._ctx = ft.OpenSecTradeContext(
                    filter_trdmarket=self.venue, host="127.0.0.1",
                    port=int(os.getenv("FUTU_PORT", "11111")),
                    security_firm=ft.SecurityFirm.FUTUSECURITIES)
        return self._ctx

    def close(self):
        if self._ctx is not None:
            self._ctx.close()
            self._ctx = None

    def accounts(self):
        return [dict(account_id=str(r["acc_id"]), market=self.market, mode=self.mode)
                for r in checked(self.ctx.get_acc_list())
                if r["trd_env"] == self._env and r["acc_status"] == "ACTIVE"
                and self.venue in r["trdmarket_auth"]
                and (self.mode == "live" or r["sim_acc_type"] in ("STOCK", "STOCK_AND_OPTION"))]

    def _call(self, method, **params):
        account = int(self._require_account())
        if account <= 0:
            raise ValueError("Invalid account")
        return checked(getattr(self.ctx, method)(trd_env=self._env, acc_id=account, **params))

    def balance(self):
        return self._call("accinfo_query", currency={"US":"USD", "HK":"HKD", "CN":"CNH"}[self.market])

    def positions(self):
        return self._call("position_list_query", position_market=self.venue)

    def orders(self):
        return self._call("order_list_query", order_market=self.venue)

    def detail(self, order_id):
        return self._call("order_list_query", order_id=identifier(order_id), order_market=self.venue)

    def history(self, start, end):
        return self._call("history_order_list_query", start=start.isoformat(), end=end.isoformat(),
                          order_market=self.venue)

    def fills(self):
        if self.mode == "paper":
            raise NotImplementedError("OpenD simulation has no fill feed. See dealt_qty on orders.")
        return self._call("deal_list_query", deal_market=self.venue)

    def _params(self, order):
        stock = Stock.parse(order.symbol)
        market = "CN" if stock.market in ("SH", "SZ") else stock.market
        if market != self.market:
            raise ValueError("Order market does not match account context")
        return dict(code=order.symbol, price=float(order.price), order_type="NORMAL")

    def preview(self, order):
        # Buying/selling limits only. This is not a reservation or an order.
        return self._call("acctradinginfo_query", **self._params(order))

    def place(self, order, *, confirm=None):
        self._allow(confirm)
        return self._call("place_order", **self._params(order), qty=order.quantity,
                          trd_side=order.side, remark=order.client_id, time_in_force="DAY",
                          fill_outside_rth=False)

    def replace(self, order_id, quantity, price, *, confirm=None):
        self._allow(confirm)
        price = positive(quantity, price)
        return self._call("modify_order", modify_order_op="NORMAL", order_id=identifier(order_id),
                          qty=quantity, price=float(price))

    def cancel(self, order_id, *, confirm=None):
        self._allow(confirm)
        return self._call("modify_order", modify_order_op="CANCEL", order_id=identifier(order_id),
                          qty=0, price=0)
