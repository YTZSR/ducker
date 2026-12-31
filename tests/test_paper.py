import unittest
from datetime import date, timedelta
from unittest.mock import patch

from ducker import Bar, Store, Stock
from ducker.data_loader.market import Batch
from ducker.data_loader.daily import daily_rows
from ducker.simulator.broker import Broker, timestamp
from ducker.simulator.paper import tick

DAY = date(2026, 1, 5)
HK = Stock.parse("HK.00700")
SH = Stock.parse("SH.600519")
T = next(HK.minutes(DAY))


class PaperTests(unittest.TestCase):
    def setUp(self):
        self.s = Store(":memory:")
        self.addCleanup(self.s.db.close)
        self.b = Broker(self.s)
        self.b.create("a","HKD",10000,at=T,fee_bps=10,slip_bps=0,participation=.1)
        for stock in (HK, SH):
            bars = [Bar(T+i*60,10,11,9,10.5,1000) for i in range(5)]
            self.s.save("yahoo",stock,Batch(bars,{b.ts for b in bars}))

    def test_limit_fifo_shared_volume_and_cancel(self):
        self.b.order("a",HK.symbol,"BUY",80,limit=9.5)
        self.b.order("a",HK.symbol,"BUY",70)
        self.b.order("a",HK.symbol,"BUY",10,limit=8)
        self.assertEqual(self.b.advance("a",T+59),0)
        self.assertEqual(self.b.advance("a",T+60),2)
        self.assertEqual(self.b.advance("a",T+60),0)
        self.b.cancel("a",2)
        self.b.advance("a",T+120)
        a = Broker(self.s).snapshot("a")
        self.assertEqual(a["cash"],9039.04)
        self.assertEqual([o["status"] for o in a["orders"]],["FILLED","CANCELLED","OPEN"])
        self.assertEqual([f["qty"] for f in a["fills"]],[80,20])
        with self.assertRaises(ValueError):
            self.b.cancel("a",1)

    def test_no_retroactive_fill(self):
        self.b.advance("a",T+15)
        self.b.order("a",HK.symbol,"BUY",10)
        self.assertEqual(self.b.advance("a",T+60),0)
        self.assertEqual(self.b.advance("a",T+120),1)
        with self.assertRaises(ValueError):
            self.b.advance("a",T)

    def test_twap_sell_reservation_and_pnl(self):
        self.b.order("a",HK.symbol,"BUY",90,slices=3)
        self.b.advance("a",T+180)
        self.assertEqual([r["qty"] for r in self.b.snapshot("a")["fills"]],[30,30,30])
        self.b.order("a",HK.symbol,"SELL",90,limit=10.5)
        with self.assertRaises(ValueError):
            self.b.order("a",HK.symbol,"SELL",1)
        self.b.advance("a",T+240)
        a = self.b.snapshot("a")
        self.assertEqual(a["positions"],{})
        self.assertEqual(a["realized"],43.15)
        self.assertEqual(a["pnl"],a["realized"])

    def test_currency_lot_t1(self):
        with self.assertRaises(ValueError):
            self.b.order("a",SH.symbol,"BUY",100)
        self.b.create("cn","CNY",50000,at=T,participation=1)
        with self.assertRaises(ValueError):
            self.b.order("cn",SH.symbol,"BUY",99)
        self.b.order("cn",SH.symbol,"BUY",100)
        self.b.advance("cn",T+60)
        with self.assertRaises(ValueError):
            self.b.order("cn",SH.symbol,"SELL",100)
        self.b.advance("cn",T+86400)
        self.b.order("cn",SH.symbol,"SELL",100)

    def test_cash_and_duplicates(self):
        self.b.create("tiny","HKD",1,at=T)
        with self.assertRaises(ValueError):
            self.b.create("tiny","HKD",2,at=T)
        self.b.order("tiny",HK.symbol,"BUY",10)
        self.b.advance("tiny",T+60)
        a = self.b.snapshot("tiny")
        self.assertEqual(a["orders"][0]["status"],"REJECTED")
        self.assertEqual(a["cash"],1)

    def test_zero_and_missing(self):
        self.s.save("yahoo",HK,Batch([Bar(T,10,11,9,10,0)],{T}))
        self.b.order("a",HK.symbol,"BUY",1)
        self.assertEqual(self.b.advance("a",T+60),0)
        self.assertEqual(self.b.advance("a",T+120),1)

    def test_delayed_live(self):
        with patch("time.time",return_value=T+5):
            self.b.create("live","HKD",50000)
            self.b.order("live",HK.symbol,"BUY",50)
        with patch("time.time",return_value=T+155), patch("ducker.simulator.paper.sync"):
            self.assertEqual(tick(self.b,"live")["new_fills"],1)
            self.assertEqual(self.b.load("live")["fills"][0]["bar_ts"],T+60)
            self.assertIn("message",tick(self.b,"live"))

    def test_offset_required(self):
        self.assertEqual(timestamp("2026-01-05T09:30+08:00"),T)
        with self.assertRaises(ValueError):
            timestamp("2026-01-05T09:30")

    def test_daily(self):
        data = dict(meta=dict(symbol="0700.HK",exchangeTimezoneName="Asia/Hong_Kong",
                              dataGranularity="1d",currency="HKD",instrumentType="EQUITY"),
                    timestamp=[T,T+86400],
                    indicators=dict(quote=[dict(open=[10]*2,high=[11]*2,low=[9]*2,
                                                close=[10]*2,volume=[100]*2)],
                                    adjclose=[dict(adjclose=[9.8,10])]),
                    events=dict(dividends={"a":dict(date=T,amount=.2)},
                                splits={"b":dict(date=T,numerator=2,denominator=1)}))
        rows = list(daily_rows(HK,dict(chart=dict(result=[data])),DAY,DAY+timedelta(days=1)))
        self.assertEqual(len(rows),1)
        self.assertEqual(rows[0][-3:],(9.8,.2,2.0))
