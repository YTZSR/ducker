from datetime import date, timedelta
import unittest
from unittest.mock import Mock

from ducker import Bar, Stock, Store, sync
from ducker.data_loader.market import Batch
from ducker.data_loader.yahoo import parse, ticker

DAY = date(2026, 12, 24)
NEXT = DAY + timedelta(days=1)
SH = Stock.parse("SH.600519")
OPEN = next(SH.minutes(DAY))


def sample(stamps, stock=SH):
    meta = dict(symbol=ticker(stock), currency=stock.currency, instrumentType="EQUITY",
                dataGranularity="1m", exchangeTimezoneName=stock.zone.key)
    quote = {k: [v]*len(stamps) for k,v in
             dict(open=10, high=11, low=9, close=10.5, volume=100).items()}
    data = dict(meta=meta, timestamp=stamps, indicators=dict(quote=[quote]))
    return dict(chart=dict(error=None, result=[data])), meta, quote


class MarketTests(unittest.TestCase):
    def test_tickers(self):
        for sym, name in [("SH.600519","600519.SS"), ("SZ.000001","000001.SZ"),
                          ("HK.00700","0700.HK"), ("HK.9988","9988.HK"),
                          ("US.BRK.B","BRK-B"), ("aapl","AAPL")]:
            self.assertEqual(ticker(Stock.parse(sym)), name)
        for bad in ("600519", "SH.1234", "US.AAPL?x=1", "HK.123456"):
            with self.assertRaises(ValueError):
                Stock.parse(bad)

    def test_hours(self):
        for sym, n in [("SH.600519",240),("SZ.000001",240),("HK.00700",330),("US.AAPL",390)]:
            stock = Stock.parse(sym)
            self.assertEqual(len(list(stock.minutes(DAY))), n)
            self.assertEqual(list(stock.minutes(date(2026,12,26))), [])

    def test_dst(self):
        us = Stock.parse("US.MSFT")
        for d, hour in [(DAY,14),(date(2026,7,8),13)]:
            self.assertEqual(next(us.minutes(d)) % 86400, hour*3600+1800)

    def test_bounds_and_partial(self):
        stamps = [OPEN-60, OPEN, OPEN+32, OPEN+7200, OPEN+12600, OPEN+12660, OPEN+86400]
        doc, _, _ = sample(stamps)
        batch = parse(SH, doc, DAY, NEXT, OPEN+12690)
        self.assertEqual([b.ts for b in batch.bars], [OPEN, OPEN+12600])
        self.assertEqual(len(batch.expected), 121)
        self.assertEqual(len(parse(SH, doc, DAY, NEXT, OPEN+90000).bars), 3)

    def test_early_close(self):
        us = Stock.parse("US.AAPL")
        start = next(us.minutes(DAY))
        doc, meta, _ = sample([start, start+210*60], us)
        meta["tradingPeriods"] = [[{"start":start,"end":start+210*60}]]
        batch = parse(us, doc, DAY, NEXT, start+86400)
        self.assertEqual(len(batch.expected), 210)
        self.assertEqual(len(batch.bars), 1)

    def test_missing_and_invalid(self):
        doc, meta, quote = sample([OPEN+60*i for i in range(5)])
        quote["low"][0] = None
        quote["close"][1] = 12
        quote["volume"][2] = -1
        quote["volume"][3] = 0
        quote["open"][4] = float("nan")
        batch = parse(SH, doc, DAY, NEXT, OPEN+300)
        self.assertEqual(batch.rejected, 4)
        self.assertEqual(batch.bars[0].volume, 0)
        meta["instrumentType"] = "INDEX"
        with self.assertRaises(ValueError):
            parse(SH, doc, DAY, NEXT, OPEN+300)

    def test_duplicate_timestamp(self):
        doc, _, quote = sample([OPEN, OPEN])
        quote["volume"][1] = 101
        batch = parse(SH, doc, DAY, NEXT, OPEN+60)
        self.assertEqual([b.volume for b in batch.bars], [101])


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        self.addCleanup(self.store.db.close)

    def test_rerun_and_repair(self):
        expected = {OPEN, OPEN+60}
        first = Batch([Bar(OPEN,1,1,1,1,0)], expected)
        for _ in range(2):
            self.store.save("yahoo", SH, first)
        self.assertEqual(self.store.coverage()[0]["missing"], 1)
        self.assertEqual(list(self.store.read(SH.symbol))[0]["flag"], "zero_volume")
        self.store.save("yahoo", SH, Batch([Bar(OPEN+60,2,2,2,2,5)], expected))
        self.assertEqual(list(self.store.read(SH.symbol,gaps=True)), [])
        self.assertEqual(len(list(self.store.read(SH.symbol, DAY, NEXT))), 2)
        self.assertEqual(list(self.store.read(SH.symbol, end=DAY)), [])
        self.assertEqual(list(self.store.read(SH.symbol, source="other")), [])

    def test_flags(self):
        bars = [Bar(OPEN+i*60,1,1,1,1,v) for i,v in enumerate([100]*10+[3000])]
        self.store.save("yahoo", SH, Batch(bars, {b.ts for b in bars}))
        self.assertEqual(list(self.store.read(SH.symbol))[-1]["flag"], "volume_spike")

    def test_chunks(self):
        provider = Mock(chunk_days=7)
        provider.name = "example"
        def fetch(stock, start, end, now):
            ts = next(stock.minutes(start))
            return Batch([Bar(ts,1,1,1,1,1)], {ts})
        provider.fetch.side_effect = fetch
        result = sync(self.store, provider, SH.symbol, DAY-timedelta(days=14), NEXT, now=OPEN+120)
        self.assertEqual(result["bars"], 3)
        self.assertEqual(len(self.store.coverage("example")), 3)
        self.assertEqual(provider.fetch.call_args.args[1:3], (DAY, NEXT))


if __name__ == "__main__":
    unittest.main()
