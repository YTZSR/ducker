from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation

from .market import Bar, Batch
from .yahoo import valid

FIELDS = ("open", "high", "low", "close", "volume")


def numbers(raw):
    try:
        prices = [float(n) for n in raw[:4]]
        volume = Decimal(str(raw[4]))
        if not volume.is_finite() or not 0 <= volume < 2**63:
            return None
        # OpenD reports fractional share volumes for US stocks. SQLite INTEGER
        # affinity preserves non-integral REAL values in these non-STRICT tables.
        value = int(volume) if volume == int(volume) else float(volume)
        if valid(*prices, value):
            return (*prices, value)
    except (InvalidOperation, TypeError, ValueError, OverflowError):
        pass
    return None


class TableFeed:
    """Convert dated OHLCV rows to exchange-local days and minute opens."""
    chunk_days = 7
    daily_chunk = 365
    end_label = True

    def fetch(self, stock, start, end, now):
        return self.parse_minutes(stock,start,end,now,self.rows(stock,start,end,"1m"))

    def parse_minutes(self, stock, start, end, now, rows):
        expected, bars, seen = set(), {}, set()
        rejected = 0
        for stamp, *values in rows:
            t = datetime.fromisoformat(stamp)
            if t.second or t.microsecond or len(stamp) < 16:
                raise ValueError(f"Invalid minute label {stamp}")
            if t.tzinfo is None:
                t = t.replace(tzinfo=stock.zone)
            ts = int(t.timestamp()) - (60 if self.end_label else 0)
            day = stock.local(ts).date()
            if not start <= day < end:
                continue
            if day not in seen:
                seen.add(day)
                expected.update(k for k in stock.minutes(day) if k+60 <= now)
            if ts not in expected:
                continue
            parsed = numbers(values)
            if parsed is None:
                rejected += 1
            else:
                bars[ts] = Bar(ts,*parsed)
        return Batch(list(bars.values()), expected, rejected)

    def daily(self, store, stock, start, end, now):
        end = min(end,stock.local(now).date())
        if start >= end:
            raise ValueError("Daily data requires a date before today")
        rows = {}
        rejected = 0
        while start < end:
            stop = min(start+timedelta(days=self.daily_chunk), end)
            for stamp,*values in self.rows(stock,start,stop,"1d"):
                day = datetime.fromisoformat(stamp).date()
                if not start <= day < stop:
                    continue
                parsed = numbers(values)
                if parsed is None:
                    rejected += 1
                    continue
                rows[day] = (self.name,stock.symbol,day.isoformat(),stock.currency,*parsed,None,None,None)
            start = stop
        if not rows:
            raise ValueError("No valid completed days")
        with store.db:
            store.db.executemany("INSERT OR REPLACE INTO bars_1d VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                                 rows.values())
        return dict(bars=len(rows),rejected=rejected,first=str(min(rows)),last=str(max(rows)))
