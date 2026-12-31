"""Read-only OpenD quote diagnostics. Each subscription belongs to this connection."""
import argparse
from datetime import datetime, timezone
import json
import time

from ducker.data_loader.providers import Futu
from ducker.paths import DATA_DIR
from ducker.data_loader.market import Stock


def book_sample(ctx, code):
    for depth in (60, 10, 1):
        ret, data = ctx.get_order_book(code, num=depth)
        if not ret:
            break
    if ret:
        return {"error":str(data)}
    result = {"requested":depth, "as_of_utc":datetime.now(timezone.utc).isoformat()}
    for side in ("Bid","Ask"):
        result[side] = [list(row[:3]) for row in data.get(side,[]) if row[0]>0 and row[1]>0]
        stamp = "svr_recv_time_"+side.lower()
        result[stamp] = data.get(stamp)
    return result


def rows(reply, fields):
    ret, data = reply
    if ret:
        return {"error":str(data)}
    return json.loads(data[[k for k in fields if k in data]].to_json(orient="records"))


def inspect_quotes(codes):
    api, ctx = Futu().connect()
    try:
        status, info = ctx.get_global_state()
        if status or str(info.get("qot_logined")).lower() not in ("true","1"):
            raise RuntimeError("Quote login required")
        result = {"utc":datetime.now(timezone.utc).isoformat(), "symbols":{}}
        ret, rights = ctx.get_user_info([api.UserInfoField.QOTRIGHT])
        if not ret:
            result["rights"] = {k:rights.get(k) for k in ("cn_qot_right","hk_qot_right","us_qot_right")}
        result["markets"] = rows(ctx.get_market_state(codes),["code","market_state"])
        for code in codes:
            item = result["symbols"][code] = {"subscriptions":{}}
            item["snapshot"] = rows(ctx.get_market_snapshot([code]),
                ["code","update_time","last_price","volume","turnover","bid_price","ask_price","lot_size"])
            for channel in (api.SubType.ORDER_BOOK,api.SubType.QUOTE,api.SubType.TICKER,api.SubType.K_1M):
                ret, msg = ctx.subscribe([code],[channel],subscribe_push=False)
                item["subscriptions"][channel] = "OK" if not ret else str(msg)
            print(code,item["subscriptions"],flush=True)
        time.sleep(2)
        for i in range(3):
            if i:
                time.sleep(3)
            for code,item in result["symbols"].items():
                if item["subscriptions"]["ORDER_BOOK"]=="OK":
                    sample = book_sample(ctx,code)
                    item.setdefault("books",[]).append(sample)
                    print(code,[(side,len(sample.get(side,[])),sample.get(side,[])[:1])
                                 for side in ("Bid","Ask")],sample.get("svr_recv_time_bid"),flush=True)
        for code,item in result["symbols"].items():
            subs = item["subscriptions"]
            if subs["QUOTE"]=="OK":
                item["quote"] = rows(ctx.get_stock_quote([code]),
                    ["code","data_date","data_time","last_price","volume","turnover"])
            if subs["TICKER"]=="OK":
                item["ticks"] = rows(ctx.get_rt_ticker(code, num=5),
                    ["time","price","volume","turnover","ticker_direction","type"])
            if subs["K_1M"]=="OK":
                item["latest_minutes"] = rows(ctx.get_cur_kline(code,3,api.KLType.K_1M,api.AuType.NONE),
                    ["time_key","open","high","low","close","volume","turnover"])
        return result
    finally:
        # Never unsubscribe another application's feeds. OpenD clears this connection's
        # subscriptions once the minimum holding period has elapsed.
        ctx.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("symbols",nargs="*",default=["SH.600519","SZ.000001","HK.00700","US.AAPL"])
    args = parser.parse_args()
    report = inspect_quotes([Stock.parse(s).symbol for s in args.symbols])
    path = DATA_DIR / datetime.now().strftime("futu_quotes_%Y%m%d_%H%M%S.json")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding="utf-8")
    print(path)
