"""Native daily quotes and dated events, independent of intraday availability."""
from urllib.parse import urlencode
from ducker.data_loader.yahoo import chart_data, read_json, ticker, valid


def daily_rows(stock, payload, start, end):
    data = chart_data(stock, payload, "1d")
    events = data.get("events", {})
    dividends, splits = {}, {}
    for event in events.get("dividends", {}).values():
        day = stock.local(event["date"]).date()
        dividends[day] = dividends.get(day, 0) + event["amount"]
    for event in events.get("splits", {}).values():
        day = stock.local(event["date"]).date()
        splits[day] = event["numerator"] / event["denominator"]
    timestamps = data.get("timestamp") or []
    if not timestamps:
        return
    ind = data["indicators"]
    quote = ind["quote"][0]
    columns = [quote[k] for k in ("open", "high", "low", "close", "volume")]
    adj = ind["adjclose"][0]["adjclose"] if ind.get("adjclose") else [None]*len(timestamps)
    for ts, o, h, l, c, v, a in zip(timestamps, *columns, adj, strict=True):
        day = stock.local(ts).date()
        if start <= day < end and valid(o, h, l, c, v):
            yield ("yahoo", stock.symbol, day.isoformat(), stock.currency, o,h,l,c,v,a,
                   dividends.get(day), splits.get(day))


def sync_daily(store, stock, start, end, now):
    # Exclude today even if the market has closed, so no partial daily row is stored.
    end = min(end, stock.local(now).date())
    if start >= end:
        raise ValueError("Daily data requires a date before today")
    query = urlencode(dict(interval="1d", period1=stock.midnight(start),
                           period2=stock.midnight(end), events="div,splits"))
    payload = read_json(f"https://query1.finance.yahoo.com/v8/finance/chart/{ticker(stock)}?{query}")
    rows = list(daily_rows(stock, payload, start, end))
    if not rows:
        raise ValueError("No valid completed days")
    with store.db:
        store.db.executemany("INSERT OR REPLACE INTO bars_1d VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", rows)
    timestamps = payload["chart"]["result"][0]["timestamp"]
    requested = sum(start <= stock.local(ts).date() < end for ts in timestamps)
    return dict(bars=len(rows), rejected=requested-len(rows), first=rows[0][2], last=rows[-1][2],
                dividends=sum(r[10] is not None for r in rows),
                splits=sum(r[11] is not None for r in rows))
