"""Read-only diagnostics. Order submission is deliberately absent from this CLI."""
import argparse
from datetime import date
import json
import os
import sys

from . import FutuGateway, FutuQuotes, WebullGateway, Webull, WebullSandbox, LimitOrder


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("broker", choices=["futu", "webull"])
    parser.add_argument("--mode", choices=["paper", "live"], default="paper")
    parser.add_argument("--market", choices=["US", "HK", "CN"], default="US")
    cmd = parser.add_subparsers(dest="action", required=True)
    for action in ("accounts", "balance", "positions", "orders", "fills"):
        cmd.add_parser(action)
    for action in ("snapshot", "book", "ticks"):
        sub = cmd.add_parser(action)
        sub.add_argument("symbol")
        if action == "ticks":
            sub.add_argument("--count", type=int, default=100)
        if action == "book":
            sub.add_argument("--depth", type=int, default=1)
    cmd.add_parser("detail").add_argument("order_id")
    history = cmd.add_parser("history")
    history.add_argument("start", type=date.fromisoformat)
    history.add_argument("end", type=date.fromisoformat)
    preview = cmd.add_parser("preview")
    preview.add_argument("symbol")
    preview.add_argument("side", choices=["BUY", "SELL"])
    preview.add_argument("quantity", type=int)
    preview.add_argument("price")
    args = parser.parse_args()
    if args.action in ("snapshot", "book", "ticks"):
        feed = FutuQuotes() if args.broker == "futu" else (
            WebullSandbox() if args.mode == "paper" else Webull())
        if args.action == "snapshot":
            result = feed.snapshot(args.symbol)
        elif args.action == "book":
            result = feed.book(args.symbol, args.depth)
        else:
            result = feed.ticks(args.symbol, args.count)
    else:
        variable = f"{args.broker}_{args.mode}_ACCOUNT_ID".upper()
        account = os.getenv(variable)
        if args.action != "accounts" and not account:
            parser.error("Set " + variable + " to select an account")
        gateway = (FutuGateway(args.mode, account, args.market) if args.broker == "futu"
                   else WebullGateway(args.mode, account))
        with gateway as api:
            if args.action == "preview":
                result = api.preview(LimitOrder(args.symbol, args.side, args.quantity, args.price))
            elif args.action == "detail":
                result = api.detail(args.order_id)
            elif args.action == "history":
                if args.start > args.end:
                    parser.error("start must not be after end")
                result = api.history(args.start, args.end)
            else:
                result = getattr(api, args.action)()
    print(json.dumps(result, default=str, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, ValueError, OSError) as error:
        sys.exit(str(error))
