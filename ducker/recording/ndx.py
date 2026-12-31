"""Nasdaq-100 regular-session OpenD recorder. Invoked by Windows Task Scheduler."""
import argparse
from datetime import datetime, time as clock, timedelta, timezone
import json
import os
from pathlib import Path
from queue import Empty
import re
import shutil
import subprocess
import sys
import time
import traceback
from zoneinfo import ZoneInfo

from ducker.recording.capture import DEPTH, NS, PushQueue, Sink
from ducker.paths import DATA_DIR
from ducker.data_loader.providers import Futu

ET = ZoneInfo("America/New_York")
INDEX = "US..NDX"
ROOT = DATA_DIR / "push" / "NDX"
CONTROL = ROOT / "_control"
RESERVE = 10 * 1024**3


def write_json(path, obj):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def checked(result):
    ret, data = result
    if ret:
        raise RuntimeError(str(data))
    return data


def session(day, days):
    if not days:
        raise RuntimeError("Empty OpenD trading calendar")
    dates = {item["time"]: item["trade_date_type"] for item in days}
    if str(day) not in dates:
        return None
    hours = {"WHOLE": 16, "MORNING": 13}
    end = hours.get(dates[str(day)])
    if not end:
        raise RuntimeError(f"Unknown trading session: {dates[str(day)]}")
    return datetime.combine(day, clock(9, 30), ET), datetime.combine(day, clock(end), ET)


def calendar(ctx, day):
    info = checked(ctx.get_global_state())
    if str(info.get("qot_logined")).lower() not in ("true", "1"):
        raise RuntimeError("OpenD quote login required")
    days = checked(ctx.request_trading_days(code="US.AAPL", start=str(day-timedelta(days=8)),
                                            end=str(day)))
    return session(day, days)


def members(ctx):
    table = checked(ctx.get_plate_stock(INDEX))
    codes = sorted(set(table.code.tolist()))
    if not 95 <= len(codes) <= 115 or any(
            not re.fullmatch(r"US\.[A-Z0-9][A-Z0-9.-]{0,15}", code) for code in codes):
        raise RuntimeError(f"Unexpected NDX response ({len(codes)} symbols)")
    return codes


def subscribe(ft, ctx, codes, stream):
    channels = [ft.SubType.ORDER_BOOK, ft.SubType.TICKER]
    stream.install(ft, ctx)
    for i in range(0, len(codes), 40):
        checked(ctx.subscribe(codes[i:i+40], channels, is_first_push=False, subscribe_push=True,
                              extended_time=False, session=ft.Session.RTH))
    result = checked(ctx.query_subscription(False))
    for channel in channels:
        missing = set(codes) - set(result["sub_list"].get(channel, []))
        if missing:
            raise RuntimeError(f"Missing {channel} subscriptions: {sorted(missing)}")
    return {k: result[k] for k in ("own_used", "remain")}


class DailySink(Sink):
    segment_ns = 300 * NS

    def __init__(self, folder, run, codes):
        super().__init__(folder)
        self.run = run
        self.codes = set(codes)
        for code in codes:
            (folder / code).mkdir(parents=True, exist_ok=True)

    def part_path(self, code, kind, index):
        if code not in self.codes:
            raise ValueError("Unsubscribed symbol")
        return self.path / code / f"{code}.{kind}.{self.run}.{index:03}.jsonl.gz.part"


def space():
    if shutil.disk_usage(ROOT).free < RESERVE:
        raise RuntimeError("Below 10 GiB disk reserve. Recording suspended.")


def stamp():
    return datetime.now(ET).isoformat(timespec="seconds")


def status(state, **extra):
    write_json(CONTROL / "status.json", dict(state=state, updated_et=stamp(), **extra))


def record(ft, ctx, bounds, codes):
    opening, closing = bounds
    folder = ROOT / str(opening.date())
    run = datetime.now(timezone.utc).strftime("%H%M%S_%fZ")
    stream = PushQueue(32768, wall_clock=True)
    stream.start, stream.end = [int(t.timestamp()) * NS for t in bounds]
    sink = DailySink(folder, run, codes)
    meta = dict(run=run, index=INDEX, symbols=codes, depth=DEPTH, segment_seconds=300,
                open_et=opening.isoformat(), close_et=closing.isoformat(), started_et=stamp(),
                callbacks=sink.counts, trades=sink.trades, short_books=sink.short_books,
                errors=stream.errors)
    manifest = folder / f"session-{run}.json"

    def checkpoint(state):
        meta.update(state=state, updated_et=stamp(), queue_peak=stream.peak)
        write_json(manifest, meta)
        status(state, manifest=str(manifest), close_et=meta["close_et"],
               symbols=len(codes), callbacks=sum(sink.counts.values()), trades=sum(sink.trades.values()),
               queue=stream.queue.qsize(), short_books=sum(sink.short_books.values()),
               errors=stream.errors)

    state = "failed"
    try:
        meta["quota"] = subscribe(ft, ctx, codes, stream)
        meta["subscribed_et"] = stamp()
        if os.name == "nt":
            # A transient request to prevent idle sleep, leaving display sleep enabled.
            # It expires when this worker thread exits.
            import ctypes
            meta["prevent_idle_sleep"] = bool(ctypes.windll.kernel32.SetThreadExecutionState(0x80000001))
        next_check = 0
        last_event = max(time.time_ns(), stream.start)
        while (now := time.time_ns()) < stream.end:
            if now >= next_check:
                space()
                if ctx.status != "READY" or now - last_event > 90 * NS:
                    raise RuntimeError("OpenD disconnected or no push for 90s")
                sink.flush()
                checkpoint("armed" if now < stream.start else "recording")
                next_check = now + 15 * NS
            try:
                event = stream.queue.get(timeout=min(.25, (stream.end-now)/NS))
            except Empty:
                continue
            stream.save(sink, event)
            last_event = event[3]
        state = "closed"
    except Exception as exc:
        meta["failure"] = str(exc)
        raise
    finally:
        with stream.lock:
            stream.end = 0
        try:
            while not stream.queue.empty():
                stream.save(sink, stream.queue.get_nowait())
        finally:
            sink.close()
            meta["empty_channels"] = [f"{s}.{k}" for s in codes for k in ("book","ticker")
                                      if not sink.counts[f"{s}.{k}"]]
            checkpoint(state)


def connect():
    try:
        return Futu().connect()
    except RuntimeError as exc:
        if os.name != "nt" or "OpenD unavailable" not in str(exc):
            raise
        # Launch the installed GUI only if absent. Never send credentials or unlock trades.
        app = Path(os.environ["LOCALAPPDATA"]) / "Programs" / "FutuOpenD"
        candidates = list(app.glob("Futu_OpenD_*_Windows/Futu_OpenD_*_Windows/FutuOpenD.exe"))
        if not candidates:
            raise
        exe = max(candidates, key=lambda p: p.stat().st_mtime)
        command = ("if (!(Get-Process -Name FutuOpenD -ErrorAction SilentlyContinue)) { "
                   "Start-Process -WindowStyle Hidden -FilePath $env:DUCKER_OPEND "
                   "-WorkingDirectory (Split-Path $env:DUCKER_OPEND) }")
        subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", command],
                       env=dict(os.environ, DUCKER_OPEND=str(exe)), check=True,
                       creationflags=subprocess.CREATE_NO_WINDOW, timeout=20)
        time.sleep(8)
        return Futu().connect()


def run(check=False):
    now = datetime.now(ET)
    day = now.date()
    marker = CONTROL / "finished.json"
    if not check:
        if marker.exists() and json.loads(marker.read_text(encoding="utf-8"))["date"] == str(day):
            return
        if now.weekday() >= 5 or not clock(9, 23) <= now.time() < clock(16):
            status("outside_window")
            return
    space()
    ft, ctx = connect()
    try:
        bounds = calendar(ctx, day)
        if check:
            codes = members(ctx)
            quota = checked(ctx.query_subscription())
            result = dict(checked_et=stamp(), index=INDEX, symbols=codes, available=quota["remain"],
                          session=[t.isoformat() for t in bounds] if bounds else [])
            write_json(CONTROL / "check.json", result)
            print(len(codes), "symbols", result["session"], quota["remain"], "available")
            return
        if not bounds or datetime.now(ET) >= bounds[1]:
            status("holiday" if not bounds else "closed")
        else:
            record(ft, ctx, bounds, members(ctx))
        write_json(marker, {"date": str(day)})
    finally:
        ctx.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Read calendar and constituents only")
    args = parser.parse_args()
    if os.name == "nt" and DATA_DIR.drive.upper() != "D:":
        raise RuntimeError("NDX requires D: storage")
    CONTROL.mkdir(parents=True, exist_ok=True)
    if sys.stdout is None:
        sys.stdout = sys.stderr = (CONTROL / "collector.log").open("a", encoding="utf-8", buffering=1)
    with (CONTROL / "collector.lock").open("a+b") as lock:
        if os.name == "nt":
            import msvcrt
            lock.seek(0)
            try:
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError:
                return
        try:
            run(args.check)
        except Exception as exc:
            if not args.check:
                status("error", message=str(exc))
            print(stamp(), file=sys.stderr)
            traceback.print_exc()
            return 1


if __name__ == "__main__":
    raise SystemExit(main())
