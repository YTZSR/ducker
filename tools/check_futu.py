"""Verify Futu OpenD quote login and the Ducker history path, without trade access."""
from datetime import timedelta
import argparse
import sys
import time

from ducker import Stock, Store, sync
from ducker.data_loader.providers import Futu


def probe(symbol):
    stock = Stock.parse(symbol)
    feed = Futu()
    api, ctx = feed.connect()
    try:
        ret, info = ctx.get_global_state()
        if ret != api.RET_OK:
            raise RuntimeError("Unable to query OpenD quote status")
        if str(info.get("qot_logined")).lower() not in ("1", "true"):
            raise RuntimeError("OpenD quote server is not logged in")
        print("OpenD quote login OK")
    finally:
        ctx.close()

    now = int(time.time())
    today = stock.local(now).date()
    start = today - timedelta(days=5)
    failures = 0
    with Store() as store:
        for interval in ("1d","1m"):
            try:
                if interval == "1d":
                    result = feed.daily(store,stock,start,today,now)
                    rows = list(store.daily(symbol,start,today,source="futu"))
                else:
                    result = sync(store,feed,symbol,start,today,now=now)
                    rows = list(store.read(symbol,start,today,source="futu"))
                if not rows:
                    raise ValueError("No stored rows")
                key = "day" if interval == "1d" else "local_time"
                print(stock.symbol,interval,result,"stored:",len(rows),rows[0][key],rows[-1][key])
            except (RuntimeError,ValueError,OSError) as exc:
                print(interval,exc,file=sys.stderr)
                failures += 1
    return int(failures > 0)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("symbol", nargs="?", default="HK.00700")
    try:
        sys.exit(probe(parser.parse_args().symbol))
    except (RuntimeError,ValueError,OSError) as exc:
        sys.exit(str(exc))
