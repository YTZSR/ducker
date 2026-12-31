"""24/7 OKX one-minute bars. Keep prices and quantities as exact exchange strings."""
from datetime import datetime, timezone
from decimal import Decimal
import re
import sqlite3

from .paths import DATA_DIR

DB = DATA_DIR / "crypto" / "okx.sqlite3"
MINUTE = 60_000


def instrument_id(value):
    symbol = value.upper()
    if not re.fullmatch(r"[A-Z0-9]+-[A-Z0-9]+(?:-SWAP)?", symbol):
        raise ValueError("Use OKX instrument IDs such as BTC-USDT")
    return symbol


def iso(ts):
    return datetime.fromtimestamp(ts/1000, timezone.utc).isoformat(timespec="minutes")


def connect(path=DB):
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=20)
    db.row_factory = sqlite3.Row
    db.execute("""CREATE TABLE IF NOT EXISTS bars_1m (
        symbol TEXT NOT NULL, ts_ms INTEGER NOT NULL,
        open TEXT NOT NULL, high TEXT NOT NULL, low TEXT NOT NULL, close TEXT NOT NULL,
        volume TEXT NOT NULL, vol_ccy TEXT NOT NULL, vol_quote TEXT NOT NULL,
        PRIMARY KEY(symbol,ts_ms)
    ) WITHOUT ROWID""")
    return db


def parse_bar(symbol, row):
    ts, o, h, l, c, vol, ccy, quote, confirmed = row
    if confirmed != "1":
        return None
    numbers = list(map(Decimal,(o,h,l,c,vol,ccy,quote)))
    if not all(x.is_finite() for x in numbers):
        raise ValueError(f"Non-finite bar at {ts}")
    a,b,d,e = numbers[:4]
    if (int(ts)%MINUTE or not 0 < d <= min(a,e) <= max(a,e) <= b or min(numbers[4:]) < 0):
        raise ValueError(f"Invalid bar at {ts}")
    return symbol,int(ts),o,h,l,c,vol,ccy,quote


def sync(db, client, symbol, start, end):
    """Walk missing ranges backwards. Each committed page is resumable."""
    symbol = instrument_id(symbol)
    if start >= end or start % MINUTE or end % MINUTE:
        raise ValueError("Expected a nonempty UTC minute range [start, end)")
    cursor, inserted, requests = end, 0, 0
    while cursor > start:
        low = max(start, cursor-300*MINUTE)
        size = (cursor-low)//MINUTE
        count = db.execute("SELECT COUNT(*) FROM bars_1m WHERE symbol=? AND ts_ms>=? AND ts_ms<?",
                           (symbol,low,cursor)).fetchone()[0]
        if count == size:
            cursor = low
            continue
        page = client.candles(symbol, cursor, size)
        requests += 1
        if not page:
            break
        earliest = min(int(row[0]) for row in page)
        if earliest >= cursor:
            raise RuntimeError("Non-advancing OKX pagination cursor")
        rows = [parse_bar(symbol, row) for row in page if start <= int(row[0]) < cursor]
        with db:
            before = db.total_changes
            db.executemany("INSERT OR IGNORE INTO bars_1m VALUES (?,?,?,?,?,?,?,?,?)",
                           (row for row in rows if row is not None))
            inserted += db.total_changes - before
        cursor = earliest
    found = db.execute("SELECT COUNT(*) FROM bars_1m WHERE symbol=? AND ts_ms>=? AND ts_ms<?",
                       (symbol,start,end)).fetchone()[0]
    return dict(symbol=symbol, start=iso(start), end_exclusive=iso(end), inserted=inserted,
                bars=found, missing=(end-start)//MINUTE-found, requests=requests)


def coverage(db):
    for symbol,first,last,n in db.execute(
            "SELECT symbol,MIN(ts_ms),MAX(ts_ms),COUNT(*) FROM bars_1m GROUP BY symbol"):
        yield dict(symbol=symbol, first=iso(first), last=iso(last), bars=n,
                   missing=(last-first)//MINUTE+1-n)
