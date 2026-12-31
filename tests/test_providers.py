from datetime import date, timedelta
import os
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from ducker import Stock, Store, sync
from ducker.simulator.broker import Broker
from ducker.data_loader.providers import Futu, IFind, Tencent


SH = Stock.parse("SH.600519")
DAY = date(2026,12,23)
END = DAY+timedelta(days=1)
T = next(SH.minutes(DAY))


def ths(stamps):
    fields = {k:[v]*len(stamps) for k,v in dict(open=10,high=12,low=9,close=11,volume=5000).items()}
    return {"tables":[dict(thscode="600519.SH",time=stamps,table=fields)]}


def frame(label):
    result = Mock()
    result.to_dict.return_value = [dict(code=SH.symbol,time_key=label,open=10,high=11,
                                        low=9,close=10,volume=5000.0)]
    return result


class Feeds(TestCase):
    def setUp(self):
        patcher = patch.dict(os.environ, {}, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.store = Store(":memory:")
        self.addCleanup(self.store.db.close)

    def test_ifind_refresh_minute_and_daily(self):
        os.environ["IFIND_REFRESH_TOKEN"]="fake"
        feed = IFind()
        feed.post = Mock(side_effect=[{"data":{"access_token":"test"}},
                    ths(["2026-12-23 09:31","2026-12-23 09:32","2026-12-23 12:00"]),
                    ths(["2026-12-23"])])
        self.assertEqual(sync(self.store,feed,SH.symbol,DAY,END,now=T+65)["bars"],1)
        self.assertEqual(feed.daily(self.store,SH,DAY,END,T+86400)["bars"],1)
        self.assertEqual([call.args[0] for call in feed.post.call_args_list],
                         ["get_access_token","high_frequency","cmd_history_quotation"])
        self.assertEqual(feed.post.call_args_list[2].args[2]["enddate"],str(DAY))
        self.assertEqual(list(self.store.daily(SH.symbol,source="ifind"))[0]["close"],11)
        self.assertEqual(list(self.store.read(SH.symbol,source="ifind"))[0]["local_time"],
                         "2026-12-23T09:30:00+08:00")
        self.assertFalse(list(self.store.read(SH.symbol)))

    def test_ifind_missing_token_wrong_ticker_and_misaligned(self):
        with self.assertRaises(ValueError):
            IFind().token()
        feed = IFind()
        feed.access = "test"
        data = ths(["2026-12-23 09:31"])
        feed.post = Mock(return_value=data)
        with self.assertRaises(ValueError):
            feed.fetch(Stock.parse("SZ.000001"),DAY,END,T+70)
        data["tables"][0]["table"]["high"] = []
        with self.assertRaises(ValueError):
            feed.fetch(SH,DAY,END,T+70)

    def context(self):
        feed = Futu()
        ctx = Mock()
        api = SimpleNamespace(RET_OK=0, KLType=SimpleNamespace(K_1M="min", K_DAY="day"),
                              AuType=SimpleNamespace(NONE="unadjusted"))
        feed.connect = Mock(return_value=(api,ctx))
        return feed,ctx

    @patch("ducker.data_loader.providers.socket.create_connection")
    def test_opend_handshake(self, connect):
        sdk = Mock()
        ctx = sdk.OpenQuoteContext.return_value
        with patch.dict("sys.modules", {"futu": sdk}):
            ctx.status = "CONNECTED"
            with patch("ducker.data_loader.providers.time.monotonic", side_effect=[0,13]):
                with self.assertRaisesRegex(RuntimeError, "handshake timed out"):
                    Futu().connect()
            ctx.close.assert_called_once()
            ctx.status = "READY"
            self.assertEqual(Futu().connect(), (sdk,ctx))
            sdk.OpenQuoteContext.assert_called_with(host="127.0.0.1",port=11111,is_async_connect=True)

    def test_futu_pagination_and_paper_isolation(self):
        feed,ctx = self.context()
        ctx.request_history_kline.side_effect = [(0,frame("2026-12-23 09:31:00"),b"page"),
                                                  (0,frame("2026-12-23 09:32:00"),None)]
        sync(self.store,feed,SH.symbol,DAY,END,now=T+120)
        self.assertEqual(ctx.request_history_kline.call_args.kwargs["page_req_key"],b"page")
        self.assertEqual(ctx.request_history_kline.call_args.kwargs["autype"],"unadjusted")
        ctx.close.assert_called_once()
        b = Broker(self.store)
        for source, expected in (("yahoo",0),("futu",1)):
            b.create(source,"CNY",10000,at=T,source=source)
            b.order(source,SH.symbol,"BUY",100)
            self.assertEqual(b.advance(source,T+60),expected)

    def test_futu_daily_and_error(self):
        feed, ctx = self.context()
        ctx.request_history_kline.return_value = (0,frame("2026-12-23 00:00:00"),None)
        self.assertEqual(feed.daily(self.store,SH,DAY,END,T+86400)["first"],str(DAY))
        self.assertEqual(ctx.request_history_kline.call_args.kwargs["ktype"],"day")
        ctx.request_history_kline.side_effect = [(0,frame("2026-12-23 09:31:00"),b"p"),
                                                  (-1,"no permission",None)]
        with self.assertRaises(RuntimeError):
            sync(self.store,feed,SH.symbol,DAY,END,now=T+60)
        self.assertEqual(ctx.close.call_count,2)
        self.assertEqual(self.store.coverage("futu"),[])

    def test_us_fractional_volume_and_early_close(self):
        feed,ctx = self.context()
        us = Stock.parse("US.AAPL")
        start = next(us.minutes(DAY))
        row = frame("2026-12-23 09:31:00")
        row.to_dict.return_value[0].update(code=us.symbol,volume=100.9984)
        ctx.request_history_kline.return_value = (0,row,None)
        ctx.request_trading_days.return_value = (0,[])
        sync(self.store,feed,us.symbol,DAY,END,now=start+86400)
        ctx.request_trading_days.return_value = (0,[dict(time=str(DAY), trade_date_type="MORNING")])
        sync(self.store,feed,us.symbol,DAY,END,now=start+86400)
        self.assertEqual(self.store.coverage("futu")[0]["missing"],209)
        self.assertEqual(next(self.store.read(us.symbol,source="futu"))["volume"],100.9984)
        broker = Broker(self.store)
        broker.create("US","USD",5000,at=start,source="futu")
        broker.order("US",us.symbol,"BUY",10)
        broker.advance("US",start+60)
        self.assertEqual(broker.snapshot("US")["fills"][0]["qty"],5)

    def test_tencent_lot_units_and_us_suffix(self):
        feed = Tencent()
        data = {"day":[[str(DAY),"10","11","12","9","50.0"]]}
        feed.history = Mock(side_effect=[data,{"qt":{"usAAPL":["","","AAPL.OQ"]}},data])
        for stock,vol in [(SH,5000),(Stock.parse("US.AAPL"),50)]:
            feed.daily(self.store,stock,DAY,END,T+2*86400)
            r = list(self.store.daily(stock.symbol,source="tencent"))[0]
            self.assertEqual((r["close"],r["volume"]),(11,vol))
        self.assertEqual(feed.history.call_args.args[0],"usAAPL.OQ")
