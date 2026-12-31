import base64
from contextlib import closing
import hmac
from io import BytesIO
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock,patch
from urllib.error import URLError

from ducker.crypto_store import connect, sync, coverage, MINUTE, parse_bar
from ducker.okx import OKX

SYMBOL = "BTC-USDT"


def candle(i, complete="1"):
    return [str(i*MINUTE),"10.0","11","9","10.1","0.000000013456789","1","1",complete]


class CryptoDataTests(TestCase):
    def test_resume_and_confirm(self):
        with TemporaryDirectory() as tmp, closing(connect(Path(tmp)/"data.sqlite3")) as db:
            client=Mock()
            client.candles.side_effect=[
                [candle(301,"0")]+[candle(i) for i in range(300,1,-1)],
                [candle(1),candle(0)],
                [candle(301),candle(300)]]
            first=sync(db,client,SYMBOL,0,302*MINUTE)
            self.assertEqual((first["inserted"],first["missing"]),(301,1))
            self.assertEqual(client.candles.call_args_list[1].args,(SYMBOL,2*MINUTE,2))
            second=sync(db,client,SYMBOL,0,302*MINUTE)
            self.assertEqual(second["inserted"],1)
            self.assertEqual(sync(db,client,SYMBOL,0,302*MINUTE)["requests"],0)
            self.assertEqual(next(coverage(db))["missing"],0)
            self.assertEqual(db.execute("SELECT volume FROM bars_1m LIMIT 1").fetchone()[0],
                             "0.000000013456789")

    def test_invalid_and_stalled_history(self):
        bad=candle(1)
        bad[2]="NaN"
        with self.assertRaises(ValueError):
            parse_bar(SYMBOL,bad)
        with TemporaryDirectory() as tmp, closing(connect(Path(tmp)/"test.db")) as db:
            client=Mock()
            client.candles.return_value=[candle(1)]
            with self.assertRaises(RuntimeError):
                sync(db,client,SYMBOL,0,MINUTE)


class OKXTests(TestCase):
    def client(self,mode="demo"):
        api=OKX(mode)
        api._pace=Mock()
        api.server_ms=Mock(return_value=1704067200000)
        api.opener=Mock()
        api.instrument=Mock(return_value=dict(instType="SPOT",state="live",
                                              tickSz="0.1",lotSz="0.0001",minSz="0.0002"))
        return api

    def test_preview_and_live_gate(self):
        api=self.client("live")
        self.assertTrue(api.limit(SYMBOL,"sell","1","20000")["preview"])
        self.assertTrue(api.cancel(SYMBOL,"ABC")["preview"])
        for qty,price in (("0.0001","10"),("1","10.03"),("0.00021","10"),("-1","10")):
            with self.assertRaises(ValueError):
                api.limit(SYMBOL,"buy",qty,price)
        with self.assertRaises(ValueError):
            api.limit(SYMBOL,"buy","1","20000",submit=True)
        with self.assertRaises(ValueError):
            api.cancel(SYMBOL,"ABC",submit=True)
        api.opener.open.assert_not_called()

    @patch.dict(os.environ,{"OKX_DEMO_API_KEY":"demo-test","OKX_DEMO_SECRET":"test",
                            "OKX_DEMO_PASSPHRASE":"test-phrase"})
    def test_demo_signing_and_no_replay(self):
        api=self.client()
        api.opener.open.return_value=BytesIO(b'{"code":"0","data":[{"sCode":"0","ordId":"123"}]}')
        result=api.limit(SYMBOL,"buy","0.002","50000",submit=True)
        req=api.opener.open.call_args.args[0]
        self.assertEqual(req.get_header("X-simulated-trading"),"1")
        self.assertEqual(req.get_header("Ok-access-key"),"demo-test")
        self.assertEqual(json.loads(req.data)["clOrdId"],result["client_id"])
        self.assertEqual(json.loads(req.data)["tdMode"],"cash")
        msg=b"2024-01-01T00:00:00.000ZPOST/api/v5/trade/order"+req.data
        self.assertEqual(req.get_header("Ok-access-sign"),
                         base64.b64encode(hmac.digest(b"test",msg,"sha256")).decode())
        api.opener.open.side_effect=URLError("timeout")
        with self.assertRaisesRegex(RuntimeError,"clOrdId=ABC"):
            api.cancel(SYMBOL,"ABC",submit=True)
        self.assertEqual(api.opener.open.call_count,2)

    @patch.dict(os.environ,{"OKX_LIVE_API_KEY":"mock","OKX_LIVE_SECRET":"x",
                            "OKX_LIVE_PASSPHRASE":"x"},clear=True)
    def test_environment_separation(self):
        with self.assertRaisesRegex(RuntimeError,"OKX_DEMO"):
            self.client().balance()
        api=self.client("live")
        api.opener.open.return_value=BytesIO(b'{"code":"0","data":[{"sCode":"51000"}]}')
        with self.assertRaisesRegex(RuntimeError,"51000"):
            api.cancel(SYMBOL,"ABC",submit=True,confirm_live=True)
        req=api.opener.open.call_args.args[0]
        self.assertIsNone(req.get_header("X-simulated-trading"))
        self.assertEqual(req.get_header("Ok-access-key"),"mock")
