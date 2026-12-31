"""Minute-bar paper exchange. Monetary balances and costs are integer cents."""
from decimal import Decimal, ROUND_HALF_UP

D = Decimal
ACTIVE = ("OPEN", "PARTIAL")


def cents(amount):
    return int((D(str(amount)) * 100).quantize(D("1"), rounding=ROUND_HALF_UP))


def position():
    return dict(qty=0, cost=0, locked=0, lock_day=None, mark=None, mark_ts=None)


def available(account, symbol, day):
    pos = account["positions"].get(symbol, position())
    reserved = sum(o["qty"] - o["filled"] for o in account["orders"]
                   if o["symbol"] == symbol and o["side"] == "SELL" and o["status"] in ACTIVE)
    locked = pos["locked"] if pos["lock_day"] == day else 0
    return pos["qty"] - locked - reserved


def execution_price(order, bar, slip_bps):
    """Limit touches may fill at the limit. Marketable orders start at the open."""
    buy = order["side"] == "BUY"
    op, high, low = (D(str(bar[k])).quantize(D(".0001"), rounding=ROUND_HALF_UP)
                     for k in ("open", "high", "low"))
    slip = D(str(slip_bps)) / 10000
    price = min(high, op*(1+slip)) if buy else max(low, op*(1-slip))
    if order["limit"] is not None:
        limit = D(order["limit"])
        if (buy and low > limit) or (not buy and high < limit):
            return None
        price = min(limit, price) if buy else max(limit, price)
    return price.quantize(D(".0001"), rounding=ROUND_HALF_UP)


def settle(account, order, pos, bar, price, qty):
    value = cents(price*qty)
    fee = cents(price*qty*D(str(account["fee_bps"]))/10000)
    if order["side"] == "BUY":
        if value + fee > account["cash"]:
            order.update(status="REJECTED" if not order["filled"] else "CANCELLED",
                         reason="insufficient cash at execution")
            return False
        account["cash"] -= value + fee
        pos["cost"] += value + fee
        pos["qty"] += qty
        if account["currency"] == "CNY":
            if pos["lock_day"] != bar["day"]:
                pos.update(locked=0, lock_day=bar["day"])
            pos["locked"] += qty
    else:
        if qty > pos["qty"]:
            raise ValueError("Short sale blocked")
        cost = (pos["cost"] * qty + pos["qty"] // 2) // pos["qty"]
        pos["cost"] -= cost
        pos["qty"] -= qty
        account["cash"] += value - fee
        account["realized"] += value - fee - cost
    order["filled"] += qty
    order["status"] = "FILLED" if order["filled"] == order["qty"] else "PARTIAL"
    account["fees"] += fee
    account["fills"].append(dict(order_id=order["id"], symbol=order["symbol"],
                                 side=order["side"], bar_ts=bar["ts"], ts=bar["ts"]+60,
                                 qty=qty, price=str(price), value=value, fee=fee))
    return True


def match(account, bar):
    """FIFO per account/symbol. All competing orders share one participation cap."""
    symbol = bar["symbol"]
    pos = account["positions"].setdefault(symbol, position())
    pos.update(mark=bar["close"], mark_ts=bar["ts"]+60)
    remaining = int(D(str(bar["volume"])) * D(str(account["participation"])))
    for order in account["orders"]:
        if (order["status"] not in ACTIVE or order["symbol"] != symbol
                or bar["ts"] < order["eligible"] or not bar["volume"]):
            continue
        lot = order["lot"]
        # Cumulative TWAP target by positive-volume bar, carry missed slices forward.
        order["elapsed"] += 1
        slices = order["slices"]
        target = order["qty"] * min(slices, order["elapsed"]) // slices
        qty = min(remaining, target - order["filled"]) // lot * lot
        if qty <= 0:
            continue
        price = execution_price(order, bar, account["slip_bps"])
        if price is not None and settle(account, order, pos, bar, price, qty):
            remaining -= qty
