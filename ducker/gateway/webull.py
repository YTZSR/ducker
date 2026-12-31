"""Webull HK equities. Stock orders use the unified v3 order API."""
from datetime import datetime, time, timezone
from zoneinfo import ZoneInfo

from ducker import Stock
from ducker.data_loader.webull_client import connect, request
from .base import Gateway, identifier, positive


def payload(order):
    stock = Stock.parse(order.symbol)
    market = "CN" if stock.market in ("SH", "SZ") else stock.market
    row = dict(client_order_id=order.client_id, combo_type="NORMAL", symbol=stock.code,
               instrument_type="EQUITY", market=market, side=order.side, time_in_force="DAY",
               order_type="ENHANCED_LIMIT" if market == "HK" else "LIMIT",
               quantity=str(order.quantity), limit_price=order.price, entrust_type="QTY")
    if market == "US":
        row["support_trading_session"] = "CORE"
    return row


class WebullGateway(Gateway):
    broker = "webull"

    def __init__(self, mode="paper", account_id=None):
        super().__init__(mode, account_id)
        self._client = None

    @property
    def client(self):
        if self._client is None:
            self._client = connect(self.mode, trading=True)
        return self._client

    def close(self):
        self._client = None

    def accounts(self):
        return [dict(account_id=str(a["account_id"]), mode=self.mode)
                for a in request(self.client.account_v2.get_account_list)]

    def balance(self):
        return request(self.client.account_v2.get_account_balance, self._require_account())

    def positions(self):
        return request(self.client.account_v2.get_account_position, self._require_account())

    def _pages(self, method, **kwargs):
        account = self._require_account()
        rows, seen = [], set()
        while True:
            page = request(method, account, **kwargs)
            rows.extend(page["data"] or [])
            key = page.get("pagination_key")
            if not key:
                return rows
            if key in seen or len(seen) >= 1000:
                raise ValueError("Webull pagination stalled")
            seen.add(key)
            kwargs["pagination_key"] = key

    def orders(self):
        return self._pages(self.client.order_v3.list_order_open)

    def fills(self):
        return self._pages(self.client.order_v3.list_order_executions)

    def history(self, start, end):
        if start > end:
            raise ValueError("Invalid history range")

        def utc(day, clock):
            local = datetime.combine(day, clock, ZoneInfo("Asia/Hong_Kong"))
            return local.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")

        return self._pages(self.client.order_v3.list_order_history,
                           start_time=utc(start, time.min), end_time=utc(end, time.max))

    def detail(self, order_id):
        return request(self.client.order_v3.get_order_detail, self._require_account(), identifier(order_id))

    def preview(self, order):
        return request(self.client.order_v3.preview_order, self._require_account(), [payload(order)])

    def place(self, order, *, confirm=None):
        self._allow(confirm)
        return request(self.client.order_v3.place_order, self._require_account(), [payload(order)])

    def replace(self, order_id, quantity, price, *, confirm=None):
        self._allow(confirm)
        change = dict(client_order_id=identifier(order_id), quantity=str(quantity),
                      limit_price=positive(quantity, price))
        return request(self.client.order_v3.replace_order, self._require_account(), [change])

    def cancel(self, order_id, *, confirm=None):
        self._allow(confirm)
        return request(self.client.order_v3.cancel_order, self._require_account(), identifier(order_id))
