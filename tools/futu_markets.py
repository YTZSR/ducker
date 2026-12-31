"""Futu read-only market diagnostics. Use python -m tools.futu_markets after login."""
import argparse
from datetime import datetime, timedelta, timezone
import json
import sys
import time

from ducker import Store, Stock, sync
from ducker.paths import DATA_DIR
from ducker.data_loader.providers import Futu

SAMPLES = ["SH.600519","SZ.000001","HK.00700","US.AAPL"]


def stamp():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def unpack(result):
    ret, data = result
    if ret != 0:
        raise RuntimeError(str(data)[:300])
    return data


def attempt(fn):
    try:
        return fn()
    except Exception as exc:
        return {"error":str(exc)[:360]}


def book(ctx, symbol, depth=10):
    raw = unpack(ctx.get_order_book(symbol,num=depth))
    data = {"sample_utc":stamp(),"requested_depth":depth}
    for side in ("Bid","Ask"):
        levels = [list(r[:3]) for r in raw.get(side,[]) if r[0] > 0 and r[1] > 0]
        data[side] = levels
        data[side+"_time"] = raw.get("svr_recv_time_"+side.lower())
    return data


def history(store, feed, stock, freq, days):
    now = int(time.time())
    end = stock.local(now).date()
    start = end-timedelta(days=days)
    if freq == "1m":
        stats = sync(store,feed,stock.symbol,start,end,now=now)
        rows = list(store.read(stock.symbol,start,end,source="futu"))
        key = "local_time"
    else:
        stats = feed.daily(store,stock,start,end,now)
        rows = list(store.daily(stock.symbol,start,end,source="futu"))
        key = "day"
    return dict(stats, first=rows[0][key],last=rows[-1][key],stored=len(rows))


def snapshot(ctx,symbol):
    df = unpack(ctx.get_market_snapshot([symbol]))
    row = df.to_dict("records")[0]
    return {k:row[k] for k in ("code","update_time","last_price","bid_price","ask_price",
                               "bid_vol","ask_vol","volume","turnover","suspension") if k in row}


def subscribe(ctx,ft,symbol):
    unpack(ctx.subscribe([symbol],[ft.SubType.ORDER_BOOK],subscribe_push=False))
    return True


def sample(ctx, symbol):
    for depth in (10,5,1):
        try:
            return book(ctx,symbol,depth)
        except RuntimeError as exc:
            if depth==1:
                raise exc


def probe(symbols, minute_days, daily_days):
    feed = Futu()
    ft, ctx = feed.connect()
    report = {"started":stamp(),"samples":{}}
    try:
        state = unpack(ctx.get_global_state())
        if str(state.get("qot_logined")).lower() not in ("1","true"):
            raise RuntimeError("OpenD quote server not logged in")
        print("Quote login OK",flush=True)
        from futu.common.constant import UserInfoField
        def rights():
            data = unpack(ctx.get_user_info([UserInfoField.QOTRIGHT]))
            return {k:data[k] for k in ("cn_qot_right","sh_qot_right","sz_qot_right",
                                        "hk_qot_right","us_qot_right") if k in data}
        report["rights"] = attempt(rights)
        report["history_used_remaining_before"] = attempt(lambda:unpack(ctx.get_history_kl_quota(False))[:2])
        report["sub_remaining_before"] = attempt(lambda:unpack(ctx.query_subscription())["remain"])
        report["markets"] = attempt(lambda:unpack(ctx.get_market_state(symbols)).to_dict("records"))
        subscribed = []
        for symbol in symbols:
            result = report["samples"][symbol] = {}
            result["snapshot"] = attempt(lambda:snapshot(ctx,symbol))
            result["subscription"] = attempt(lambda:subscribe(ctx,ft,symbol))
            if result["subscription"] is True:
                subscribed.append(symbol)
            print(symbol, "order book subscription",result["subscription"],flush=True)
        if subscribed:
            time.sleep(2)
            for symbol in subscribed:
                report["samples"][symbol]["book1"] = attempt(lambda:sample(ctx,symbol))
            time.sleep(5)
            for symbol in subscribed:
                report["samples"][symbol]["book2"] = attempt(lambda:sample(ctx,symbol))
        with Store() as store:
            for symbol in symbols:
                stock = Stock.parse(symbol)
                for freq,days in (("1m",minute_days),("1d",daily_days)):
                    result = attempt(lambda:history(store,feed,stock,freq,days))
                    report["samples"][symbol][freq] = result
                    print(symbol,freq,result,flush=True)
        report["history_used_remaining_after"] = attempt(lambda:unpack(ctx.get_history_kl_quota(False))[:2])
    finally:
        ctx.close()
    report["finished"] = stamp()
    path = DATA_DIR / "futu_markets.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report,ensure_ascii=False,indent=2,default=str),encoding="utf-8")
    print(path.resolve())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("symbols",nargs="*",default=SAMPLES)
    parser.add_argument("--minute-days",type=int,default=7)
    parser.add_argument("--daily-days",type=int,default=365)
    args = parser.parse_args()
    try:
        probe(list(dict.fromkeys(Stock.parse(s).symbol for s in args.symbols)),args.minute_days,args.daily_days)
    except (OSError,ValueError,RuntimeError) as exc:
        sys.exit(str(exc))
