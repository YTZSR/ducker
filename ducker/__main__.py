import argparse
import csv
from collections import deque
from datetime import date, timedelta
import sys
import time

from ducker import Store, Stock, sync
from ducker.paths import data_path
from ducker.data_loader.providers import SOURCES
from ducker.data_loader.store import DEFAULT_DB


def main():
    parser = argparse.ArgumentParser(prog="python -m ducker")
    parser.add_argument("--db", type=data_path, default=DEFAULT_DB)
    commands = parser.add_subparsers(dest="command", required=True)
    fetch = commands.add_parser("sync", help="Download minute or daily stock bars")
    fetch.add_argument("--interval", choices=["1m", "1d"], default="1m")
    fetch.add_argument("symbols", nargs="+")
    window = fetch.add_mutually_exclusive_group()
    window.add_argument("--days", type=int, help="Calendar days (default 7, daily excludes today)")
    window.add_argument("--start", type=date.fromisoformat)
    fetch.add_argument("--end", type=date.fromisoformat, help="Exclusive exchange-local date")
    status = commands.add_parser("status", help="Stored observations by source")
    status.add_argument("--interval", choices=["1m","1d"], default="1m")
    commands.add_parser("report", help="Create an offline interactive HTML dashboard")
    for command in ("show", "export", "gaps"):
        sub = commands.add_parser(command)
        sub.add_argument("symbol")
        if command != "gaps":
            sub.add_argument("--interval", choices=["1m", "1d"], default="1m")
        sub.add_argument("--start", type=date.fromisoformat, default=date.min)
        sub.add_argument("--end", type=date.fromisoformat, default=date.max, help="Exclusive date")
        if command == "export":
            sub.add_argument("output", type=data_path)
        else:
            sub.add_argument("--limit", type=int, default=10)
    for command in commands.choices.values():
        command.add_argument("--source", choices=SOURCES, default="yahoo")
    args = parser.parse_args()
    if args.command != "sync" and not args.db.is_file():
        parser.error("No database. Run sync first.")
    with Store(args.db) as store:
        if args.command == "sync":
            failed = False
            now = int(time.time())
            provider = SOURCES[args.source]()
            for symbol in dict.fromkeys(args.symbols):
                try:
                    stock = Stock.parse(symbol)
                    today = stock.local(now).date()
                    end = args.end or today + timedelta(days=1)
                    if args.interval == "1d":
                        end = min(end, today)
                    start = args.start or end - timedelta(days=7 if args.days is None else args.days)
                    if args.interval == "1d":
                        from ducker.data_loader.daily import sync_daily
                        download = sync_daily if args.source == "yahoo" else provider.daily
                        stats = download(store, stock, start, end, now)
                    else:
                        stats = sync(store, provider, symbol, start, end, now=now)
                    print(args.source, stock.symbol, start, "to", end, "(exclusive)", stats, flush=True)
                except Exception as exc:
                    print(symbol, "ERROR", exc, file=sys.stderr)
                    failed = True
            return int(failed)
        if args.command == "status":
            if args.interval == "1d":
                print("source symbol first_day last_day bars")
                for r in store.db.execute("""SELECT source,symbol,MIN(day),MAX(day),COUNT(*)
                        FROM bars_1d WHERE source=? GROUP BY symbol ORDER BY symbol""",(args.source,)):
                    print(*r)
                return 0
            print("symbol     local_day   bars missing zero_volume")
            for r in store.coverage(args.source):
                print("{symbol:<10} {day} {bars:5d} {missing:7d} {zero_volume:11d}".format(**r))
            return 0
        if args.command == "report":
            from ducker.data_loader.report import report
            suffix = "" if args.source == "yahoo" else "."+args.source
            print(report(store, args.db.with_suffix(suffix+".report.html"),args.source))
            return 0
        if args.start >= args.end:
            parser.error("Expected start < end")
        if getattr(args, "interval", "1m") == "1d":
            rows = store.daily(args.symbol, args.start, args.end, source=args.source)
        else:
            rows = store.read(args.symbol, args.start, args.end, source=args.source, gaps=args.command == "gaps")
        if args.command == "export":
            first = next(rows, None)
            if not first:
                parser.error("No bars in range")
            args.output.parent.mkdir(parents=True, exist_ok=True)
            with args.output.open("x", encoding="utf-8-sig", newline="") as file:
                writer = csv.DictWriter(file, fieldnames=list(first))
                writer.writeheader()
                writer.writerow(first)
                writer.writerows(rows)
            print(args.output)
        else:
            if args.limit < 1:
                parser.error("Expected positive limit")
            tail = deque(rows, maxlen=args.limit)
            if not tail:
                print("No matching rows")
            else:
                writer = csv.DictWriter(sys.stdout, fieldnames=list(tail[0]), lineterminator="\n")
                writer.writeheader()
                writer.writerows(tail)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, OSError) as exc:
        sys.exit(str(exc))
