"""Read-only Yahoo Finance chart adapter. No cookies or credentials required."""
from datetime import date, timedelta
import json
import math
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from ducker.data_loader.market import Stock, Bar, Batch


def ticker(stock: Stock):
    if stock.market == "HK":
        return f"{int(stock.code):04d}.HK"
    return stock.code + {"SH": ".SS", "SZ": ".SZ", "US": ""}[stock.market]


def read_json(url):
    request = Request(url, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"})
    for attempt in range(3):
        try:
            with urlopen(request, timeout=15) as response:
                return json.load(response)
        except HTTPError as exc:
            if exc.code not in (429, 500, 502, 503, 504) or attempt == 2:
                detail = exc.read(512).decode("utf-8", "replace")
                raise RuntimeError(f"Yahoo HTTP {exc.code}: {detail}") from exc
            delay = exc.headers.get("Retry-After", "")
            if delay.isdigit() and int(delay) > 30:
                raise RuntimeError(f"Rate limited, retry after {delay}s") from exc
            time.sleep(int(delay) if delay.isdigit() else 2 ** (attempt + 1))
        except (URLError, TimeoutError, json.JSONDecodeError):
            if attempt == 2:
                raise
            time.sleep(2 ** attempt)


def chart_data(stock, payload, interval):
    chart = payload["chart"]
    if chart.get("error") or not chart.get("result"):
        raise ValueError(f"No chart: {chart.get('error')}")
    data = chart["result"][0]
    meta = data["meta"]
    if (meta["symbol"].upper() != ticker(stock) or meta["exchangeTimezoneName"] != stock.zone.key
            or meta["currency"] != stock.currency or meta["dataGranularity"] != interval
            or meta.get("instrumentType") != "EQUITY"):
        raise ValueError(f"Unexpected instrument, timezone, currency or interval: {meta.get('symbol')}")
    return data


def valid(o, h, l, c, v):
    return (all(isinstance(x, (float, int)) and math.isfinite(x) and x > 0 for x in (o,h,l,c))
            and l <= min(o,c) <= max(o,c) <= h and isinstance(v, (int,float))
            and math.isfinite(v) and v >= 0)


def parse(stock: Stock, payload: dict, start: date, end: date, now: int) -> Batch:
    data = chart_data(stock, payload, "1m")
    meta = data["meta"]
    stamps = data.get("timestamp") or []
    if not stamps:
        return Batch([], set())
    quote = data["indicators"]["quote"][0]
    columns = [quote[k] for k in ("open", "high", "low", "close", "volume")]
    if any(len(col) != len(stamps) for col in columns):
        raise ValueError("Inconsistent OHLCV lengths")

    # Intersect the provider's actual session (including early closes) with
    # regular exchange hours. Reject out-of-window snapshots and unfinished bars.
    days = {}
    for group in meta.get("tradingPeriods") or []:
        for p in group:
            day = stock.local(p["start"]).date()
            days.setdefault(day, []).append((p["start"], p["end"]))
    for ts in stamps:
        day = stock.local(ts).date()
        days.setdefault(day, [(stock.midnight(day), stock.midnight(day + timedelta(days=1)))])
    expected = {ts for day, periods in days.items() if start <= day < end
                for ts in stock.minutes(day) if ts + 60 <= now
                and any(a <= ts < b for a, b in periods)}
    result = {}
    rejected = 0
    for ts, o, h, l, c, v in zip(stamps, *columns):
        if ts not in expected:
            continue
        if not valid(o,h,l,c,v):
            rejected += 1
            continue
        result[ts] = Bar(ts, o, h, l, c, v)
    return Batch(list(result.values()), expected, rejected)


class Yahoo:
    name = "yahoo"
    chunk_days = 7

    def fetch(self, stock: Stock, start: date, end: date, now: int) -> Batch:
        query = urlencode(dict(interval="1m", period1=stock.midnight(start),
                              period2=min(stock.midnight(end), now), includePrePost="false"))
        url = f"https://query1.finance.yahoo.com/v8/finance/chart/{ticker(stock)}?{query}"
        return parse(stock, read_json(url), start, end, now)
