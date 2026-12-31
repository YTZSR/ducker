"""Ducker OKX spot terminal. Public market data, separate demo and live trading."""
import argparse
from contextlib import closing
from datetime import date, datetime, timezone
from decimal import InvalidOperation
import json
import sys
import time

from .crypto_store import MINUTE, connect, coverage, instrument_id, iso, sync
from .okx import OKX


def output(obj):
    print(json.dumps(obj, ensure_ascii=False), flush=True)


def midnight(d):
    return int(datetime(d.year,d.month,d.day,tzinfo=timezone.utc).timestamp())*1000


def update(api, args):
    symbols = list(dict.fromkeys(args.symbols))
    day = MINUTE*1440
    if args.days <= 0:
        raise ValueError("Use --days > 0")
    with closing(connect()) as db:
        last = {}
        while True:
            failed = False
            try:
                end = api.server_ms()//MINUTE*MINUTE
                if getattr(args,"end",None):
                    end = min(end,midnight(args.end))
                for symbol in symbols:
                    start = midnight(args.start) if getattr(args,"start",None) else end-args.days*day
                    if symbol in last:
                        start = min(end-5*MINUTE,last[symbol]-MINUTE)
                    try:
                        result = sync(db,api,symbol,start,end)
                        output(result)
                        if result["missing"]:
                            failed = True
                        else:
                            last[symbol] = end
                    except (OSError, RuntimeError) as exc:
                        print(symbol,exc,file=sys.stderr,flush=True)
                        failed = True
            except (OSError, RuntimeError) as exc:
                print(exc,file=sys.stderr,flush=True)
                failed = True
            if args.command != "watch":
                return int(failed)
            time.sleep(60 - (time.time()-5)%60)


def main():
    parser = argparse.ArgumentParser(description=__doc__,allow_abbrev=False)
    parser.add_argument("--mode",choices=("demo","live"),default="demo")
    subs = parser.add_subparsers(dest="command",required=True)
    for action in ("sync","watch"):
        p = subs.add_parser(action)
        p.add_argument("symbols",nargs="+",type=instrument_id)
        window = p.add_mutually_exclusive_group()
        window.add_argument("--days",type=int,default=1)
        if action == "sync":
            window.add_argument("--start",type=date.fromisoformat,help="UTC date, inclusive")
            p.add_argument("--end",type=date.fromisoformat,help="UTC date, exclusive")
    subs.add_parser("status")
    subs.add_parser("balance")
    for action in ("show","rules","limit","order","cancel"):
        p = subs.add_parser(action, allow_abbrev=False)
        p.add_argument("symbol",type=instrument_id)
        if action == "show":
            p.add_argument("--limit",type=int,default=5)
        if action == "limit":
            p.add_argument("side",choices=("buy","sell"))
            p.add_argument("--size",required=True,help="Base currency units")
            p.add_argument("--price",required=True,help="Quote currency per unit")
        if action in ("order","cancel"):
            p.add_argument("client_id",help="clOrdId")
        if action in ("limit","cancel"):
            p.add_argument("--submit",action="store_true",help="Send to the exchange")
            p.add_argument("--confirm-live",action="store_true",help="Acknowledge real-money action")
    args = parser.parse_args()
    api = OKX(args.mode)
    if args.command in ("sync","watch"):
        return update(api,args)
    if args.command in ("status","show"):
        with closing(connect()) as db:
            if args.command=="status":
                output(list(coverage(db)))
            else:
                if not 1 <= args.limit <= 10000:
                    raise ValueError("Use --limit 1..10000")
                for row in db.execute("SELECT * FROM bars_1m WHERE symbol=? ORDER BY ts_ms DESC LIMIT ?",
                                      (args.symbol,args.limit)):
                    output(dict(row, utc=iso(row["ts_ms"])))
    elif args.command=="rules":
        info = api.instrument(args.symbol)
        fields = ("instId","instType","state","tickSz","lotSz","minSz","baseCcy","quoteCcy")
        output(dict(mode=api.mode,rules={k:info[k] for k in fields}))
    elif args.command=="balance":
        output(dict(mode=api.mode,balances=[
            {k:item.get(k) for k in ("ccy","availBal","cashBal","frozenBal")}
            for account in api.balance() for item in account["details"]]))
    elif args.command=="order":
        output(dict(mode=api.mode,orders=api.order(args.symbol,args.client_id)))
    elif args.command=="limit":
        output(api.limit(args.symbol,args.side,args.size,args.price,
                         submit=args.submit,confirm_live=args.confirm_live))
    elif args.command=="cancel":
        output(api.cancel(args.symbol,args.client_id,submit=args.submit,confirm_live=args.confirm_live))


if __name__=="__main__":
    try:
        sys.exit(main())
    except (ValueError,RuntimeError,OSError,InvalidOperation) as exc:
        sys.exit(str(exc))
    except KeyboardInterrupt:
        sys.exit(130)
