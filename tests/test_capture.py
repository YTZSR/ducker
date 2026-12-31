import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from ducker.recording.capture import NS, PushQueue, Sink, normalize
from ducker.recording.push_stats import analyze, records

CODE="US.AAPL"


def sample_book(n=67):
    levels=[(i,1.5,0,{}) for i in range(1,n+1)]
    return dict(code=CODE,Bid=levels,Ask=levels[::-1])


def tick(seq,kind="REALTIME"):
    return dict(code=CODE,sequence=seq,price=10,volume=.000452,push_data_type=kind)


class PushTests(TestCase):
    def test_depth_and_order(self):
        row=normalize("book",sample_book())
        self.assertEqual((len(row["bid"]),len(row["ask"])),(60,60))
        self.assertEqual(row["bid"][0],(67,1.5,0))
        self.assertEqual(row["ask"][0],(1,1.5,0))
        self.assertEqual(len(normalize("book",sample_book(2))["ask"]),2)

    def test_window_queue_and_bad_payload(self):
        stream=PushQueue(1)
        stream.start,stream.end=10,20
        with patch("ducker.recording.capture.time.perf_counter_ns",side_effect=[9,10,19,20]):
            for _ in range(4):
                stream.accept("book",lambda _: (-1, "error"),None)
        event=stream.queue.get_nowait()
        self.assertEqual(event[-1],0)
        stream.save(None,event)
        self.assertEqual(stream.errors,{"book_queue_full":1,"book_decode":1})

    def test_rotation_audit_and_replay(self):
        with TemporaryDirectory() as tmp:
            folder=Path(tmp)
            sink=Sink(folder)
            seq=9223372036854775809
            for i in (0,1,60,61):
                sink.write("book",sample_book(),i*NS,i*NS)
                sink.write("ticker",[tick(seq+i),tick(seq+i+100),tick(1,"CACHE")],i*NS,i*NS)
            sink.write("ticker",[tick(seq),tick(1,"BYDISCONN")],62*NS,62*NS)
            sink.close()
            self.assertEqual(len(list(folder.glob("*.gz"))),4)
            meta=dict(status="complete",errors={},duration_ns=63*NS,start_utc="a",stop_utc="b",
                      symbols=[CODE],queue_peak=1,callbacks=sink.counts,raw_bytes=sink.raw,
                      trades=sink.trades,start_ns=0,depth=60)
            (folder/"session.json").write_text(json.dumps(meta))
            stats=analyze(folder)
            self.assertEqual(stats["issues"],[])
            data=stats["streams"][CODE+".ticker"]
            self.assertEqual((data["callbacks"],data["trade_rows"],data["realtime_trades"]),(5,14,8))
            self.assertEqual((data["duplicates"],data["peak_trades"]),(1,2))
            first=next(records(folder,CODE,"ticker"))["trades"][0]
            self.assertEqual(first["sequence"],str(seq))
            self.assertEqual(first["volume"],.000452)
            self.assertEqual(stats["streams"][CODE+".book"]["unchanged"],3)
            (folder/"incomplete.part").touch()
            with self.assertRaises(ValueError):
                analyze(folder)
