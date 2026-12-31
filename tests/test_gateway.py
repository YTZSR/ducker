from datetime import date
import os
from unittest import TestCase
from unittest.mock import Mock, patch

from ducker import Stock
from ducker.data_loader.providers import MINUTE
from ducker.gateway import FutuGateway, FutuQuotes, LimitOrder, WebullGateway, WebullSandbox
from ducker.gateway.webull import payload


def response(obj):
    r = Mock(status_code=200)
    r.json.return_value = obj
    return r


class GateTests(TestCase):
    def setUp(self):
        self.order = LimitOrder("US.AAPL", "BUY", 1, "12.30")
        self.f = FutuGateway(account_id="123")
        self.f._ctx = Mock()
        self.f.ctx.get_acc_list.return_value = (0, [
            dict(acc_id=123, trd_env="SIMULATE", acc_status="ACTIVE",
                 sim_acc_type="STOCK", trdmarket_auth=["US"]),
            dict(acc_id=124, trd_env="REAL", acc_status="ACTIVE", trdmarket_auth=["US"]),
            dict(acc_id=125, trd_env="SIMULATE", acc_status="ACTIVE",
                 sim_acc_type="OPTION", trdmarket_auth=["US"])])
        self.w = WebullGateway(account_id="123")
        self.w._client = Mock()
        self.w.client.account_v2.get_account_list.return_value = response([{"account_id":"123"}])

    def test_rejects_invalid_input(self):
        for q, p in [(True, "10"), (-1, "1"), (1.5, "1"), (0, "1"), (1, "0"),
                     (1, "NaN"), (1, "Infinity"), (1, "-10"), (1, "1e200")]:
            with self.assertRaises(ValueError):
                LimitOrder("US.AAPL", "SELL", q, p)
        for sym in ("HK.700", "AAPL", "bad"):
            with self.assertRaises(ValueError):
                LimitOrder(sym, "BUY", 1, "1")
        with self.assertRaises(ValueError):
            FutuGateway(mode="REAL")

    def test_no_writes_by_default(self):
        for g in (self.w, self.f, FutuGateway("live", "123"), WebullGateway("live", "123")):
            for method, args in [(g.place, (self.order,)), (g.cancel, ("1",)),
                                 (g.replace, ("1", 3, "5"))]:
                with self.assertRaises(PermissionError):
                    method(*args)
                with self.assertRaises(PermissionError):
                    method(*args, confirm="PAPER" if g.mode == "live" else "LIVE")

    @patch.dict(os.environ, {"DUCKER_LIVE_ACCOUNT":"webull:999"})
    def test_wrong_live_account(self):
        for g in (FutuGateway("live", "999"), WebullGateway("live", "123")):
            with self.assertRaises(PermissionError):
                g.place(self.order, confirm="LIVE")

    def test_futu_sim_routing(self):
        self.assertEqual([a["account_id"] for a in self.f.accounts()], ["123"])
        self.f.ctx.place_order.return_value = (0, [])
        self.f.ctx.modify_order.return_value = (0, [])
        self.f.place(self.order, confirm="PAPER")
        kw = self.f.ctx.place_order.call_args.kwargs
        self.assertEqual((kw["acc_id"], kw["trd_env"], kw["trd_side"]), (123, "SIMULATE", "BUY"))
        self.f.replace("44", 2, "13", confirm="PAPER")
        self.f.cancel("44", confirm="PAPER")
        self.assertEqual([x.kwargs["modify_order_op"] for x in self.f.ctx.modify_order.call_args_list],
                         ["NORMAL", "CANCEL"])
        self.f.ctx.unlock_trade.assert_not_called()
        with self.assertRaises(NotImplementedError):
            self.f.fills()

    def test_account_and_market_mismatch(self):
        with self.assertRaises(ValueError):
            self.f.preview(LimitOrder("HK.00700", "BUY", 100, "300"))
        other = FutuGateway("paper", "124")
        other._ctx = self.f.ctx
        with self.assertRaises(ValueError):
            other.cancel("44", confirm="PAPER")
        self.f.ctx.modify_order.assert_not_called()
        self.assertEqual(FutuGateway("live", market="CN").venue, "HKCC")

    def test_webull_payload(self):
        self.assertEqual(payload(self.order)["support_trading_session"], "CORE")
        hk = payload(LimitOrder("HK.00700", "BUY", 100, "300"))
        self.assertEqual((hk["order_type"], hk["symbol"]), ("ENHANCED_LIMIT", "00700"))
        self.assertNotIn("support_trading_session", hk)
        self.assertEqual(payload(LimitOrder("SZ.000001", "BUY", 100, "9"))["market"], "CN")

    def test_webull_dry_run_and_routing(self):
        api = self.w.client.order_v3
        for method in (api.preview_order, api.place_order, api.replace_order, api.cancel_order):
            method.return_value = response({})
        self.w.preview(self.order)
        api.place_order.assert_not_called()
        self.w.place(self.order, confirm="PAPER")
        api.place_order.assert_called_once_with("123", [payload(self.order)])
        self.w.replace("44", 3, "20", confirm="PAPER")
        api.replace_order.assert_called_once_with("123", [
            {"client_order_id":"44", "quantity":"3", "limit_price":"20"}])
        self.w.cancel("44", confirm="PAPER")
        api.cancel_order.assert_called_once_with("123", "44")

    def test_webull_history_calendar_and_paging(self):
        method = self.w.client.order_v3.list_order_history
        method.side_effect = [response({"data":[1], "pagination_key":"p"}), response({"data":[2]})]
        self.assertEqual(self.w.history(date(2026,1,1), date(2026,1,2)), [1,2])
        self.assertEqual(method.call_args.kwargs, dict(start_time="2025-12-31T16:00:00.000Z",
                         end_time="2026-01-02T15:59:59.999Z", pagination_key="p"))

    def test_webull_repeated_cursor(self):
        self.w.client.order_v3.list_order_open.return_value = response({"data":[], "pagination_key":"1"})
        with self.assertRaises(ValueError):
            self.w.orders()

    def test_timeout_is_not_retried(self):
        api = self.w.client.order_v3
        api.place_order.side_effect = TimeoutError("private payload")
        with self.assertRaises(RuntimeError) as error:
            self.w.place(self.order, confirm="PAPER")
        self.assertNotIn("private payload", str(error.exception))
        api.place_order.assert_called_once()

    def test_missing_webull_credentials_fail_closed(self):
        with patch.dict(os.environ, {}, clear=True), self.assertRaisesRegex(ValueError, "SANDBOX"):
            WebullGateway().accounts()

    def test_stock_bars_and_timezone(self):
        feed = WebullSandbox()
        feed._api = Mock()
        stock = Stock.parse("US.AAPL")
        self.assertNotEqual(feed.name, MINUTE["webull"].name)
        rows = [{"time":"2026-01-05T14:30:00.000+0000", "open":"2", "high":"3",
                 "low":"1", "close":"2", "volume":"0.5"}]
        feed.api.get_batch_history_bar.return_value = response({"result":[{"symbol":"AAPL","result":rows}]})
        start, end = date(2026,1,5), date(2026,1,6)
        batch = feed.fetch(stock, start, end, stock.midnight(end))
        self.assertEqual(batch.bars[0].ts, stock.midnight(start)+570*60)
        self.assertEqual(batch.bars[0].volume, 0.5)
        self.assertEqual(feed.api.get_batch_history_bar.call_args.args, (["AAPL"],"US_STOCK","M1",1200))
        with self.assertRaises(ValueError):
            feed.fetch(Stock.parse("US.MSFT"), start, end, stock.midnight(end))

    def test_depth_validation(self):
        for feed, n in ((FutuQuotes(),61), (WebullSandbox(),51)):
            with self.assertRaises(ValueError):
                feed.book("US.AAPL", n)

    def test_webull_sdk_builds_requests_without_transport(self):
        try:
            from webull.trade.trade.v3.order_operation_v3 import OrderOperationV3
        except ImportError:
            self.skipTest("Optional Webull SDK not installed")
        transport = Mock()
        transport.get_response.return_value = response({})
        self.w.client.order_v3 = OrderOperationV3(transport)
        self.w.preview(self.order)
        self.w.place(self.order, confirm="PAPER")
        self.w.replace("abc", 10, "20.00", confirm="PAPER")
        self.w.cancel("abc", confirm="PAPER")
        requests = [call.args[0] for call in transport.get_response.call_args_list]
        self.assertEqual([r.get_action_name().split("/")[-1] for r in requests],
                         ["preview", "place", "replace", "cancel"])
        self.assertEqual(requests[1].get_body_params()["new_orders"], [payload(self.order)])
        self.assertEqual(requests[2].get_body_params()["modify_orders"][0]["quantity"], "10")
        self.assertEqual(requests[3].get_body_params()["client_order_id"], "abc")

    def test_futu_sdk_accepts_order_parameters_without_connection(self):
        try:
            import futu
        except ImportError:
            self.skipTest("Optional Futu SDK not installed")
        from inspect import signature
        self.f.ctx.place_order.return_value = (0, [])
        self.f.ctx.modify_order.return_value = (0, [])
        self.f.place(self.order, confirm="PAPER")
        self.f.replace("321", 1, "12", confirm="PAPER")
        self.f.cancel("321", confirm="PAPER")
        for name in ("place_order", "modify_order"):
            params = signature(getattr(futu.OpenSecTradeContext, name))
            for call in getattr(self.f.ctx, name).call_args_list:
                params.bind(None, **call.kwargs)
