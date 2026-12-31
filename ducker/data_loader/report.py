"""Generate a portable, read-only snapshot with no server or external scripts."""
from collections import defaultdict
from datetime import datetime, timezone
import json
from pathlib import Path

from ducker.data_loader.market import Stock


def report(store, output: Path, source="yahoo"):
    data = {}
    for symbol in sorted({r["symbol"] for r in store.coverage(source)}):
        stock = Stock.parse(symbol)
        days = defaultdict(list)
        for r in store.read(symbol, gaps=None, source=source):
            local = r["local_time"]
            days[local[:10]].append([local[11:16], r["open"], r["high"], r["low"],
                                     r["close"], r["volume"], r["flag"]])
        data[symbol] = dict(zone=stock.zone.key, currency=stock.currency, days=days)
    if not data:
        raise ValueError("No stored data")
    template = Path(__file__).with_name("report.html").read_text(encoding="utf-8")
    template = template.replace("Yahoo Finance", {"yahoo":"Yahoo Finance", "futu":"Futu OpenD",
                                                   "ifind":"同花顺 iFinD"}[source])
    snapshot = json.dumps(data, separators=(",", ":")).replace("<", r"\u003c")
    html = template.replace("DUCKER_DATA", snapshot).replace(
        "DUCKER_TIME", datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"))
    output.write_text(html, encoding="utf-8")
    return output.resolve()
