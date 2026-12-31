from datetime import date, datetime, timezone
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from ducker.recording import ndx
from ducker.recording.push_stats import records


class NdxTests(TestCase):
    def bounds(self, day, kind="WHOLE"):
        return ndx.session(date.fromisoformat(day), [{"time":day, "trade_date_type":kind}])

    def test_hours_and_dst(self):
        for day, opening, end, kind in [
            ("2026-12-31",14,21,"WHOLE"), ("2026-07-06",13,20,"WHOLE"),
            ("2026-12-24",14,18,"MORNING")]:
            a,b = self.bounds(day,kind)
            self.assertEqual((a.astimezone(timezone.utc).hour,a.minute), (opening,30))
            self.assertEqual(b.astimezone(timezone.utc).hour,end)
        self.assertIsNone(ndx.session(date(2026,12,25),[{"time":"2026-12-24","trade_date_type":"MORNING"}]))
        with self.assertRaises(RuntimeError):
            self.bounds("2026-12-31","UNKNOWN")
        with self.assertRaises(RuntimeError):
            ndx.session(date(2026,12,31),[])

    def test_subscriptions(self):
        ft,ctx,stream=Mock(),Mock(),Mock()
        codes=[f"US.S{i}" for i in range(101)]
        ft.SubType.ORDER_BOOK,ft.SubType.TICKER="book","ticker"
        ctx.subscribe.return_value=(0,None)
        data=dict(sub_list=dict(book=codes,ticker=codes),own_used=202,remain=98)
        ctx.query_subscription.return_value=(0,data)
        self.assertEqual(ndx.subscribe(ft,ctx,codes,stream)["own_used"],202)
        self.assertEqual([len(c.args[0]) for c in ctx.subscribe.call_args_list],[40,40,21])
        data["sub_list"]["ticker"]=codes[:-1]
        with self.assertRaises(RuntimeError):
            ndx.subscribe(ft,ctx,codes,stream)

    def test_session_boundary_rotation_and_restart(self):
        code="US.AAPL"
        day="2026-12-31"
        bounds=self.bounds(day)
        start,end=[int(t.timestamp())*ndx.NS for t in bounds]
        book=dict(code=code,Bid=[(1,2,1)],Ask=[(2,1,1)])
        ticks=[dict(code=code,sequence=123)]
        def mock_subscribe(ft,ctx,codes,stream):
            with patch("ducker.recording.capture.time.time_ns",side_effect=[
                    start-1,start,start+300*ndx.NS,end-1,end]):
                for row in (book,book,book,ticks,ticks):
                    stream.accept("book" if row is book else "ticker",lambda x:(0,x),row)
            return {"own_used":2}
        with TemporaryDirectory() as tmp, patch.object(ndx,"ROOT",Path(tmp)), \
                patch.object(ndx,"CONTROL",Path(tmp)), patch.object(ndx,"subscribe",mock_subscribe), \
                patch.object(ndx,"space"), patch("ducker.recording.ndx.time.time_ns",return_value=end), \
                patch("ducker.recording.ndx.os") as mock_os:
            mock_os.name="test"
            for _ in range(2):
                ndx.record(None,Mock(status="READY"),bounds,[code])
            path=Path(tmp)/day/code
            self.assertEqual(len(list(path.glob("*.gz"))),6)
            self.assertEqual(len(list(path.glob("*.part"))),0)
            self.assertEqual([r["recv_ns"] for r in records(path,code,"ticker")],[end-1]*2)
            self.assertEqual([r["offset_ns"] for r in records(path,code,"book")],[0,300*ndx.NS]*2)
            status=json.loads((Path(tmp)/"status.json").read_text())
            self.assertEqual(status["state"],"closed")
            self.assertEqual(status["short_books"],2)

    def test_weekend_no_connection(self):
        with patch.object(ndx,"datetime") as dt,patch.object(ndx,"connect") as conn, \
                patch.object(ndx,"status"):
            dt.now.return_value=datetime(2027,1,2,10,tzinfo=ndx.ET)
            ndx.run()
            conn.assert_not_called()
