"""Capture Futu US push events to per-symbol gzip JSONL segments, without polling prices."""
import argparse
from collections import Counter
from datetime import datetime, timezone
import gzip
import json
from queue import Queue, Empty, Full
import shutil
import threading
import time

from ducker.data_loader.market import Stock
from ducker.paths import DATA_DIR, data_path
from ducker.data_loader.providers import Futu

DEPTH = 60
NS = 1_000_000_000
SEGMENT = 60 * NS
DEFAULT = ["US.AAPL", "US.MSFT", "US.NVDA"]
TRADE_KEYS = ("time","price","volume","turnover","ticker_direction","sequence",
              "type","push_data_type","recv_timestamp")


def utc(ns):
    return datetime.fromtimestamp(ns / NS, timezone.utc).isoformat(timespec="milliseconds")


def normalize(kind, payload):
    if kind == "book":
        data = {"symbol":payload["code"], "book_type":payload.get("order_book_type","NORMAL"),
                "bid_time":payload.get("svr_recv_time_bid"),"ask_time":payload.get("svr_recv_time_ask")}
        for side in ("Bid","Ask"):
            levels = [r[:3] for r in payload[side] if r[0]>0 and r[1]>0]
            data[side.lower()+"_depth"] = len(levels)
            data[side.lower()] = sorted(levels, key=lambda x:x[0], reverse=side=="Bid")[:DEPTH]
        return data
    code = payload[0]["code"]
    trades = []
    for tick in payload:
        if tick["code"] != code:
            raise ValueError("Mixed symbols in a single ticker push")
        item = {k:tick.get(k) for k in TRADE_KEYS}
        if item["sequence"] is not None:
            item["sequence"] = str(item["sequence"])
        trades.append(item)
    return {"symbol":code,"trades":trades}


class Sink:
    """Write completed segments atomically. Incomplete files are explicitly marked."""
    segment_ns = SEGMENT

    def __init__(self, path):
        self.path = path
        self.active = {}
        self.raw = Counter()
        self.counts = Counter()
        self.trades = Counter()
        self.short_books = Counter()

    def finish(self,key):
        _, part, out = self.active.pop(key)
        out.close()
        part.rename(part.with_suffix(""))

    def part_path(self,code,kind,index):
        return self.path/f"{code}.{kind}.{index:06}.jsonl.gz.part"

    def write(self,kind,payload,received,offset):
        data = normalize(kind,payload)
        code = data["symbol"]
        key = (code,kind)
        index = offset//self.segment_ns
        if key in self.active and self.active[key][0]!=index:
            self.finish(key)
        if key not in self.active:
            part = self.part_path(code,kind,index)
            self.active[key] = index,part,gzip.open(part,"xb",compresslevel=5)
        data.update(recv_ns=received,offset_ns=offset,kind=kind)
        line = (json.dumps(data,separators=(",",":"),allow_nan=False)+"\n").encode()
        self.active[key][2].write(line)
        self.raw[code+"."+kind] += len(line)
        self.counts[code+"."+kind] += 1
        if kind=="ticker":
            self.trades[code] += len(data["trades"])
        elif min(len(data["bid"]), len(data["ask"])) < DEPTH:
            self.short_books[code] += 1

    def flush(self):
        for _,_,out in self.active.values():
            out.flush()

    def close(self):
        for key in list(self.active):
            self.finish(key)


class PushQueue:
    def __init__(self,capacity=8192,*,wall_clock=False):
        self.wall_clock = wall_clock
        self.queue = Queue(capacity)
        self.lock = threading.Lock()
        self.start = self.end = 0
        self.errors = Counter()
        self.peak = 0

    def accept(self,kind,handler,pb):
        # Keep decoding, sorting, JSON encoding and disk I/O off the SDK thread.
        with self.lock:
            stamp = time.time_ns() if self.wall_clock else time.perf_counter_ns()
            if self.start <= stamp < self.end:
                try:
                    received = stamp if self.wall_clock else time.time_ns()
                    self.queue.put_nowait((kind,handler,pb,received,stamp-self.start))
                    self.peak = max(self.peak,self.queue.qsize())
                except Full:
                    self.errors[kind+"_queue_full"] += 1
        return 0,None

    def install(self,api,ctx):
        class Books(api.OrderBookHandlerBase):
            def on_recv_rsp(handler,pb):
                return self.accept("book",handler.parse_rsp_pb,pb)

        class Tickers(api.TickerHandlerBase):
            def on_recv_rsp(handler,pb):
                return self.accept("ticker",handler.parse_rsp_pb,pb)

        for handler in (Books(),Tickers()):
            if ctx.set_handler(handler)!=api.RET_OK:
                raise RuntimeError("Could not install push handler")

    def save(self,sink,event):
        kind,decode,pb,received,offset = event
        ret,payload = decode(pb)
        if ret or not payload:
            self.errors[kind+"_decode"] += 1
            return
        sink.write(kind,payload,received,offset)


def capture(codes,seconds,root,warmup=3):
    api,ctx = Futu().connect()
    stream = PushQueue()
    path = data_path(root) / datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S_%fZ")
    sink = Sink(path)
    meta = dict(schema=1,symbols=codes,depth=DEPTH,requested_seconds=seconds,
                warmup=warmup,segment_seconds=60,provider="futu",status="starting",
                clock="perf_counter_ns",clock_resolution_s=time.get_clock_info("perf_counter").resolution)
    def checkpoint():
        temp = path/"session.tmp"
        temp.write_text(json.dumps(meta,indent=2),encoding="utf-8")
        temp.replace(path/"session.json")
    try:
        path.mkdir(parents=True,exist_ok=False)
        if shutil.disk_usage(path).free < 1024**3:
            raise RuntimeError("Less than 1 GiB free")
        ret,info = ctx.get_global_state()
        if ret or str(info.get("qot_logined")).lower() not in ("true","1"):
            raise RuntimeError("OpenD quote login required")
        meta["market_us"] = info.get("market_us")
        stream.install(api,ctx)
        ret,msg = ctx.subscribe(codes,[api.SubType.ORDER_BOOK,api.SubType.TICKER],
                                is_first_push=False,subscribe_push=True,extended_time=False)
        if ret:
            raise RuntimeError(str(msg))
        time.sleep(warmup)
        with stream.lock:
            wall = time.time_ns()
            start = stream.start = time.perf_counter_ns()
            stream.end = start+seconds*NS
        meta.update(start_utc=utc(wall),start_ns=wall,status="recording")
        checkpoint()
        print(path,meta["market_us"],"recording",flush=True)
        check = start+10*NS
        interrupted = False
        try:
            while True:
                now = time.perf_counter_ns()
                if now >= stream.end:
                    break
                if now >= check:
                    if shutil.disk_usage(path).free < 1024**3:
                        raise RuntimeError("Less than 1 GiB free")
                    if ctx.status != "READY":
                        raise RuntimeError("OpenD disconnected")
                    sink.flush()
                    print(round((now-start)/NS,1),"s",sum(sink.counts.values()),"pushes",
                          sum(sink.trades.values()),"ticks",stream.queue.qsize(),"queued",flush=True)
                    check = now+10*NS
                try:
                    event = stream.queue.get(timeout=min(.25,(stream.end-now)/NS))
                except Empty:
                    continue
                stream.save(sink,event)
        except KeyboardInterrupt:
            interrupted = True
        with stream.lock:
            stream.end = min(stream.end,time.perf_counter_ns())
        while not stream.queue.empty():
            stream.save(sink,stream.queue.get_nowait())
        sink.close()
        for code in codes:
            for channel in ("book","ticker"):
                if not sink.counts[code+"."+channel]:
                    stream.errors[code+"."+channel+"_empty"] += 1
        meta.update(duration_ns=stream.end-start,stop_utc=utc(wall+stream.end-start),
                    status="interrupted" if interrupted else "complete",errors=stream.errors,
                    queue_peak=stream.peak,callbacks=sink.counts,trades=sink.trades,raw_bytes=sink.raw)
        checkpoint()
        print(json.dumps(meta),flush=True)
        return path,not stream.errors and not interrupted
    finally:
        with stream.lock:
            stream.end = 0
        ctx.close()
        if meta["status"]=="recording":
            meta.update(status="failed",errors=stream.errors)
            checkpoint()
        # OpenD releases only this connection's subscriptions after the minimum period.


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("symbols",nargs="*",default=DEFAULT)
    parser.add_argument("--seconds",type=int,default=180)
    parser.add_argument("--root",default=DATA_DIR / "push")
    parser.add_argument("--no-stats",action="store_true",help="Skip end-of-run readback")
    args = parser.parse_args()
    codes = list(dict.fromkeys(Stock.parse(s).symbol for s in args.symbols))
    if args.seconds<=0 or any(not s.startswith("US.") for s in codes):
        parser.error("Use US symbols and a positive duration")
    path,ok = capture(codes,args.seconds,args.root)
    if not args.no_stats:
        from ducker.recording.push_stats import analyze
        stats = analyze(path)
        print(path/"stats.json",stats["bytes"],"bytes",stats["issues"])
        ok = ok and not stats["issues"]
    return 0 if ok else 1


if __name__=="__main__":
    raise SystemExit(main())
