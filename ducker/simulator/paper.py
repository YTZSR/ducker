"""Paper trading command line. No routing to external brokers."""
import argparse
from datetime import timedelta
import json
import time
import sys

from ducker import Store, Stock, sync
from ducker.data_loader.providers import MINUTE
from ducker.data_loader.store import DEFAULT_DB
from ducker.simulator.broker import Broker, watched, timestamp, iso


def tick(broker, name):
    a = broker.load(name)
    if a["mode"] != "live":
        raise ValueError("Use step for replay")
    symbols = watched(a)
    if not symbols:
        return {"message": "No active orders or holdings"}
    now = int(time.time())
    until = now
    oldest = min([a["clock"]] if any(p["qty"] for p in a["positions"].values()) else
                 [o["eligible"] for o in a["orders"] if o["status"] in ("OPEN", "PARTIAL")])
    if oldest < now - 28*86400:
        raise ValueError("Feed paused over 28 days. Reconcile manually before continuing")
    source = a.get("source","yahoo")
    provider = MINUTE[source]()
    for symbol in symbols:
        stock = Stock.parse(symbol)
        today = stock.local(now).date()
        start = min(stock.local(oldest).date(), today-timedelta(days=3))
        sync(broker.store, provider, symbol, start, today+timedelta(days=1), now=now)
        last = broker.db.execute("""SELECT MAX(ts) FROM bars_1m
                                  WHERE source=? AND symbol=? AND ts<=?""",
                                 (source,symbol,now-60)).fetchone()[0]
        until = min(until, last + 60)
    if until <= a["clock"]:
        return {"message": "Waiting for completed minutes", "clock": iso(a["clock"])}
    count = broker.advance(name, until, live=True, symbols=symbols)
    return {"new_fills":count, "clock":iso(until)}


def execute(broker, d):
    action = d["command"]
    if action == "accounts":
        return broker.names()
    name = d["name"]
    if action == "create":
        broker.create(name, d["currency"], float(d["cash"]),
                      source=d.get("source","yahoo"),
                      at=timestamp(d["at"]) if d.get("at") else None,
                      fee_bps=float(d.get("fee_bps",3)), slip_bps=float(d.get("slip_bps",2)),
                      participation=float(d.get("participation",0.05)))
    elif action in ("buy","sell"):
        broker.order(name, d["symbol"], action.upper(), int(d["qty"]), limit=d.get("limit") or None,
                     slices=int(d.get("slices",1)), lot=int(d["lot"]) if d.get("lot") else None)
    elif action == "cancel":
        broker.cancel(name, int(d["id"]))
    elif action == "step":
        broker.advance(name, timestamp(d["until"]))
    elif action == "tick":
        msg = tick(broker, name)
        return dict(broker.snapshot(name), feed=msg)
    elif action != "status":
        raise ValueError("Unknown action")
    return broker.snapshot(name)


def main():
    parser = argparse.ArgumentParser(prog="python -m ducker.paper")
    parser.add_argument("--db", default=DEFAULT_DB)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("accounts")
    web = commands.add_parser("serve")
    web.add_argument("--port", type=int, default=8765)
    for action in ("create","buy","sell","cancel","step","tick","watch","status"):
        cmd = commands.add_parser(action)
        cmd.add_argument("name")
        if action=="create":
            cmd.add_argument("currency", choices=["CNY","HKD","USD"])
            cmd.add_argument("cash", type=float)
            cmd.add_argument("--source", choices=MINUTE, default="yahoo")
            cmd.add_argument("--at", help="Replay start with timezone. Omit for delayed live mode")
            cmd.add_argument("--fee-bps", type=float, default=3)
            cmd.add_argument("--slip-bps", type=float, default=2)
            cmd.add_argument("--participation", type=float, default=0.05)
        elif action in ("buy","sell"):
            cmd.add_argument("symbol")
            cmd.add_argument("qty", type=int)
            cmd.add_argument("--lot", type=int)
            cmd.add_argument("--limit")
            cmd.add_argument("--slices",type=int,default=1)
        elif action=="cancel":
            cmd.add_argument("id", type=int)
        elif action=="step":
            cmd.add_argument("until")
    args = parser.parse_args()
    with Store(args.db) as store:
        broker = Broker(store)
        if args.command == "serve":
            from ducker.simulator.paper_web import serve
            serve(broker, args.port)
        elif args.command == "watch":
            if broker.load(args.name)["mode"] != "live":
                raise ValueError("Use step for replay")
            while True:
                try:
                    print(tick(broker, args.name), flush=True)
                except (RuntimeError, ValueError) as exc:
                    print(exc, file=sys.stderr)
                time.sleep(60)
        else:
            print(json.dumps(execute(broker,vars(args)), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
    except (ValueError, OSError, RuntimeError) as exc:
        sys.exit(str(exc))
