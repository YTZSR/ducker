"""SQLite minute store. Each batch commits atomically, including its coverage."""
import sqlite3
from collections import deque
from statistics import median
from datetime import date, datetime, timezone
from ducker.data_loader.market import Stock, Batch
from ducker.paths import DATA_DIR, data_path

DEFAULT_DB = DATA_DIR / "ducker.sqlite3"


class Store:
    def __init__(self, path=DEFAULT_DB):
        path = data_path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, timeout=20)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS minutes (
            source TEXT NOT NULL, symbol TEXT NOT NULL, ts INTEGER NOT NULL,
            day TEXT NOT NULL, open REAL, high REAL, low REAL, close REAL, volume INTEGER,
            PRIMARY KEY(source, symbol, ts)
        ) WITHOUT ROWID;
        CREATE INDEX IF NOT EXISTS by_day ON minutes(source, symbol, day);
        CREATE VIEW IF NOT EXISTS bars_1m AS
            SELECT * FROM minutes WHERE close IS NOT NULL;
        CREATE TABLE IF NOT EXISTS bars_1d (
            source TEXT NOT NULL, symbol TEXT NOT NULL, day TEXT NOT NULL, currency TEXT NOT NULL,
            open REAL, high REAL, low REAL, close REAL, volume INTEGER,
            adj_close REAL, dividend REAL, split_ratio REAL,
            PRIMARY KEY(source,symbol,day)
        ) WITHOUT ROWID;
        """)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.db.close()

    def daily(self, symbol, start=date.min, end=date.max, *, source="yahoo"):
        query = """SELECT * FROM bars_1d WHERE source=? AND symbol=? AND day>=? AND day<?
                   ORDER BY day"""
        for row in self.db.execute(query, (source, Stock.parse(symbol).symbol,
                                           start.isoformat(), end.isoformat())):
            yield dict(row)

    def save(self, source: str, stock: Stock, batch: Batch):
        values = {bar.ts: bar for bar in batch.bars}
        if not values.keys() <= batch.expected:
            raise ValueError("Bar outside session")
        def rows():
            for ts in sorted(batch.expected):
                bar = values.get(ts)
                fields = (bar.open, bar.high, bar.low, bar.close, bar.volume) if bar else (None,) * 5
                yield (source, stock.symbol, ts, stock.local(ts).date().isoformat(), *fields)
        with self.db:
            if batch.closed:
                self.db.executemany("""DELETE FROM minutes
                    WHERE source=? AND symbol=? AND ts=? AND close IS NULL""",
                    ((source,stock.symbol,t) for t in batch.closed))
            # A missing observation never erases an earlier valid one.
            self.db.executemany("""
                INSERT INTO minutes VALUES (?,?,?,?,?,?,?,?,?)
                ON CONFLICT(source,symbol,ts) DO UPDATE SET
                    open=excluded.open, high=excluded.high, low=excluded.low,
                    close=excluded.close, volume=excluded.volume
                WHERE excluded.close IS NOT NULL
            """, rows())

    def coverage(self, source="yahoo"):
        return [dict(row) for row in self.db.execute("""
            SELECT symbol, day, COUNT(close) AS bars, COUNT(*)-COUNT(close) AS missing,
                   SUM(CASE WHEN volume=0 THEN 1 ELSE 0 END) AS zero_volume
            FROM minutes WHERE source=? GROUP BY symbol, day ORDER BY symbol, day
        """, (source,))]

    def read(self, symbol: str, start: date = date.min, end: date = date.max,
             *, source="yahoo", gaps: bool | None = False):
        """End date exclusive. gaps=False: bars, True: gaps, None: both."""
        stock = Stock.parse(symbol)
        query = """SELECT * FROM minutes WHERE source=? AND symbol=? AND day>=? AND day<?
                   ORDER BY ts"""
        volumes = deque(maxlen=30)
        day = None
        for row in self.db.execute(query, (source, stock.symbol, start.isoformat(), end.isoformat())):
            ts = row["ts"]
            if day != row["day"]:
                volumes.clear()
                day = row["day"]
            volume = row["volume"]
            flag = ""
            if volume is None:
                flag = "missing"
            elif volume == 0:
                flag = "zero_volume"
            else:
                if len(volumes) >= 10 and volume >= 30 * median(volumes):
                    flag = "volume_spike"
                volumes.append(volume)
            if gaps is not None and gaps != (volume is None):
                continue
            yield dict(symbol=stock.symbol, local_time=stock.local(ts).isoformat(),
                       utc_time=datetime.fromtimestamp(ts, timezone.utc).isoformat(),
                       currency=stock.currency, open=row["open"], high=row["high"],
                       low=row["low"], close=row["close"], volume=row["volume"],
                       source=source, flag=flag)
