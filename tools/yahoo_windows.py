"""Measure Yahoo Chart request windows, without altering the market database."""
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import time
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from urllib.error import HTTPError
from zoneinfo import ZoneInfo

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ducker.paths import DATA_DIR

CASES = {"1m": [(29,22),(33,31),(10,2),(11,2)],
         **{freq: [(59,0),(65,61)] for freq in ("2m","5m","15m","30m","90m")},
         "60m": [(729,0),(735,731)]}


def probe(symbol, freq, now, window=None):
    query = dict(interval=freq, includePrePost="false")
    if window:
        query.update(period1=now-window[0]*86400, period2=now-window[1]*86400)
    else:
        query.update(period1=0,period2=now)
    out = dict(symbol=symbol, interval=freq, days_ago=window)
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?{urlencode(query)}"
    request = Request(url,headers={"User-Agent":"Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36"})
    try:
        with urlopen(request, timeout=20) as r:
            data = json.load(r)["chart"]["result"][0]
        zone = ZoneInfo(data["meta"]["exchangeTimezoneName"])
        timestamps = data.get("timestamp") or []
        valid = [datetime.fromtimestamp(t, zone).isoformat() for t,c in
                 zip(timestamps, data["indicators"]["quote"][0]["close"])
                 if query["period1"] <= t < query["period2"] and c is not None]
        out.update(actual=data["meta"]["dataGranularity"], count=len(valid),
                   first=min(valid,default=None), last=max(valid,default=None))
    except HTTPError as exc:
        out.update(status=exc.code, error=exc.read(500).decode("utf-8","replace"))
    except Exception as exc:
        out.update(error=str(exc))
    return out


if __name__ == "__main__":
    now = int(time.time())
    report = dict(utc=datetime.fromtimestamp(now,timezone.utc).isoformat(), results=[])
    cases = [("AAPL",freq,w) for freq,windows in CASES.items() for w in windows]
    cases += [(s,"1d",None) for s in ["600519.SS","000001.SZ","0700.HK","AAPL"]]
    cases += [("AAPL",freq,None) for freq in ("5d","1wk","1mo","3mo")]
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    for case in cases:
        row = probe(case[0],case[1],now,case[2])
        report["results"].append(row)
        (DATA_DIR / "yahoo_windows.json").write_text(json.dumps(report,indent=2),encoding="utf-8")
        print(case, row.get("count",row.get("status",row.get("error"))),flush=True)
        if row.get("status")==429:
            break
        time.sleep(.5)
