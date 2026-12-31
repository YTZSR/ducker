"""Additional quotation feeds. No broker trading APIs are used."""
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
import json
import os
import re
import socket
import time
from urllib.request import Request, HTTPRedirectHandler, build_opener

from .market import Bar, Batch
from .yahoo import Yahoo, read_json, valid

FIELDS = ("open", "high", "low", "close", "volume")


def numbers(raw):
    try:
        prices = [float(n) for n in raw[:4]]
        volume = Decimal(str(raw[4]))
        if not volume.is_finite() or not 0 <= volume < 2**63:
            return None
        # OpenD reports fractional share volumes for US stocks. SQLite INTEGER
        # affinity preserves non-integral REAL values in these non-STRICT tables.
        value = int(volume) if volume == int(volume) else float(volume)
        if valid(*prices, value):
            return (*prices, value)
    except (InvalidOperation, TypeError, ValueError, OverflowError):
        pass
    return None


class TableFeed:
    """Convert dated OHLCV rows to exchange-local days and minute opens."""
    chunk_days = 7
    daily_chunk = 365
    end_label = True

    def fetch(self, stock, start, end, now):
        return self.parse_minutes(stock,start,end,now,self.rows(stock,start,end,"1m"))

    def parse_minutes(self, stock, start, end, now, rows):
        expected, bars, seen = set(), {}, set()
        rejected = 0
        for stamp, *values in rows:
            t = datetime.fromisoformat(stamp)
            if t.second or t.microsecond or len(stamp) < 16:
                raise ValueError(f"Invalid minute label {stamp}")
            if t.tzinfo is None:
                t = t.replace(tzinfo=stock.zone)
            ts = int(t.timestamp()) - (60 if self.end_label else 0)
            day = stock.local(ts).date()
            if not start <= day < end:
                continue
            if day not in seen:
                seen.add(day)
                expected.update(k for k in stock.minutes(day) if k+60 <= now)
            if ts not in expected:
                continue
            parsed = numbers(values)
            if parsed is None:
                rejected += 1
            else:
                bars[ts] = Bar(ts,*parsed)
        return Batch(list(bars.values()), expected, rejected)

    def daily(self, store, stock, start, end, now):
        end = min(end,stock.local(now).date())
        if start >= end:
            raise ValueError("Daily data requires a date before today")
        rows = {}
        rejected = 0
        while start < end:
            stop = min(start+timedelta(days=self.daily_chunk), end)
            for stamp,*values in self.rows(stock,start,stop,"1d"):
                day = datetime.fromisoformat(stamp).date()
                if not start <= day < stop:
                    continue
                parsed = numbers(values)
                if parsed is None:
                    rejected += 1
                    continue
                rows[day] = (self.name,stock.symbol,day.isoformat(),stock.currency,*parsed,None,None,None)
            start = stop
        if not rows:
            raise ValueError("No valid completed days")
        with store.db:
            store.db.executemany("INSERT OR REPLACE INTO bars_1d VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                                 rows.values())
        return dict(bars=len(rows),rejected=rejected,first=str(min(rows)),last=str(max(rows)))


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class IFind(TableFeed):
    name = "ifind"
    base = "https://quantapi.51ifind.com/api/v1/"

    def __init__(self):
        label = os.getenv("DUCKER_IFIND_LABEL","end")
        if label not in ("start","end"):
            raise ValueError("DUCKER_IFIND_LABEL must be start or end")
        self.end_label = label == "end"
        self.access = os.getenv("IFIND_ACCESS_TOKEN")

    @staticmethod
    def code(stock):
        overrides = json.loads(os.getenv("DUCKER_IFIND_CODES","{}"))
        if stock.symbol in overrides:
            return overrides[stock.symbol]
        if stock.market == "US":
            raise ValueError("Set DUCKER_IFIND_CODES with the iFinD US code from SuperCommand")
        return f"{stock.code}.{stock.market}"

    def post(self, endpoint, headers, payload):
        request = Request(self.base+endpoint, data=json.dumps(payload).encode(),
                          headers={"Content-Type":"application/json", **headers})
        try:
            with build_opener(NoRedirect).open(request,timeout=25) as r:
                result = json.load(r)
        except (OSError, ValueError) as exc:
            raise RuntimeError(f"iFinD {endpoint}: HTTP or JSON error ({getattr(exc,'code','connection')})") from None
        if str(result.get("errorcode",0)) != "0":
            code = str(result["errorcode"])
            raise RuntimeError("iFinD "+endpoint+" error "+(code if code.lstrip("-").isdigit() else "unknown"))
        return result

    def token(self):
        if not self.access:
            refresh = os.getenv("IFIND_REFRESH_TOKEN")
            if not refresh:
                raise ValueError("Set IFIND_REFRESH_TOKEN or IFIND_ACCESS_TOKEN in your environment")
            data = self.post("get_access_token",{"refresh_token":refresh},{})
            self.access = data.get("data",{}).get("access_token")
            if not self.access:
                raise RuntimeError("iFinD returned no access token")
        return self.access

    def rows(self, stock, start, end, interval):
        code = self.code(stock)
        final = end-timedelta(days=1)
        params = dict(codes=code, indicators=",".join(FIELDS))
        if interval == "1m":
            endpoint = "high_frequency"
            params.update(starttime=f"{start} 00:00:00", endtime=f"{final} 23:59:59",
                          functionpara=dict(Interval="1",Fill="Original",CPS="no",Timeformat="LocalTime"))
        else:
            endpoint = "cmd_history_quotation"
            params.update(startdate=str(start),enddate=str(final),
                          functionpara=dict(Interval="D",Fill="Blank",CPS="1"))
        response = self.post(endpoint,{"access_token":self.token()},params)
        for table in response.get("tables") or []:
            if table["thscode"].upper() != code.upper():
                raise ValueError("iFinD symbol mismatch")
            fields = {k.lower():v for k,v in table["table"].items()}
            yield from zip(table["time"],*(fields[k] for k in FIELDS),strict=True)


class Futu(TableFeed):
    name = "futu"

    def connect(self):
        port = int(os.getenv("FUTU_PORT","11111"))
        try:
            with socket.create_connection(("127.0.0.1",port),timeout=3):
                pass
        except OSError:
            raise RuntimeError(f"OpenD unavailable on 127.0.0.1:{port}. Start and sign in to Futu OpenD.") from None
        try:
            import futu as ft
        except ImportError:
            raise RuntimeError("Install requirements-futu.txt or run with the project .venv") from None
        # The default synchronous constructor retries indefinitely, including
        # when OpenD accepts TCP connections but has not completed login.
        ctx = ft.OpenQuoteContext(host="127.0.0.1",port=port,is_async_connect=True)
        deadline = time.monotonic() + 12
        try:
            while ctx.status != "READY":
                if time.monotonic() >= deadline:
                    raise RuntimeError("OpenD handshake timed out. Check login and device verification.")
                time.sleep(0.1)
            return ft, ctx
        except BaseException:
            ctx.close()
            raise

    def fetch(self, stock, start, end, now):
        closed = set()
        rows = self.rows(stock,start,end,"1m",closed)
        batch = self.parse_minutes(stock,start,end,now,rows)
        # Only clear empty placeholders. Keep valid observations on calendar conflicts.
        batch.closed = closed - {bar.ts for bar in batch.bars}
        batch.expected.difference_update(batch.closed)
        return batch

    def rows(self,stock,start,end,interval,closed=None):
        ft, ctx = self.connect()
        key = None
        try:
            if closed is not None and stock.market in ("HK","US"):
                ret, days = ctx.request_trading_days(market=None,code=stock.symbol,
                                    start=str(start),end=str(end-timedelta(days=1)))
                if ret == ft.RET_OK:
                    for session in days:
                        if session["trade_date_type"] == "MORNING":
                            day = date.fromisoformat(session["time"])
                            hour = 12 if stock.market == "HK" else 13
                            cutoff = stock.midnight(day)+hour*3600
                            closed.update(t for t in stock.minutes(day) if t >= cutoff)
            while True:
                ret, frame, next_key = ctx.request_history_kline(
                    code=stock.symbol,start=str(start),end=str(end-timedelta(days=1)),
                    ktype=ft.KLType.K_1M if interval=="1m" else ft.KLType.K_DAY,
                    autype=ft.AuType.NONE,extended_time=False,max_count=1000,page_req_key=key)
                if ret != ft.RET_OK:
                    raise RuntimeError(f"Futu history: {frame}")
                for row in frame.to_dict("records"):
                    if row["code"] != stock.symbol:
                        raise ValueError("Futu symbol mismatch")
                    yield (row["time_key"], *(row[k] for k in FIELDS))
                if not next_key:
                    break
                if key == next_key:
                    raise ValueError("Futu repeated pagination key")
                key = next_key
        finally:
            ctx.close()


class Tencent(TableFeed):
    name = "tencent"
    daily_chunk = 365

    def __init__(self):
        self.us_codes = {}

    def history(self,code,start,end):
        query = f"{code},day,{start},{end-timedelta(days=1)},500,"
        url = "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param="+query
        data = read_json(url)
        if data.get("code") != 0 or code not in data["data"]:
            raise ValueError("Tencent request failed or unknown symbol")
        return data["data"][code]

    def rows(self,stock,start,end,interval):
        if interval != "1d":
            raise ValueError("Tencent supports daily only. Specify --interval 1d")
        code = stock.market.lower()+stock.code
        if stock.market == "US":
            if code not in self.us_codes:
                info = self.history(code,start,end).get("qt",{}).get(code,[])
                if len(info)<3 or not re.fullmatch(re.escape(stock.code)+r"\.[A-Z]+",info[2]):
                    raise ValueError("Cannot identify Tencent US exchange suffix")
                self.us_codes[code] = "us"+info[2]
            code = self.us_codes[code]
        factor = 100 if stock.market in ("SH","SZ") else 1
        # Mainland volume is rounded to board lots, so converted shares are approximate.
        for day,o,c,h,l,volume,*_ in self.history(code,start,end).get("day",[]):
            yield day,o,h,l,c,Decimal(str(volume))*factor


MINUTE = {"yahoo": Yahoo, "ifind": IFind, "futu": Futu}
SOURCES = {**MINUTE, "tencent": Tencent}
