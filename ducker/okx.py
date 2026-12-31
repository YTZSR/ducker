"""OKX V5 REST transport. Public candles always use the market feed."""
import base64
from datetime import datetime, timezone
from decimal import Decimal
import hmac
import json
import os
import re
import time
import uuid
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, build_opener

from ducker.data_loader.providers import NoRedirect


HOSTS = {"global": "openapi.okx.com", "us-au": "us.okx.com", "eu": "eea.okx.com"}


class OKX:
    def __init__(self, mode="demo"):
        if mode not in ("demo", "live"):
            raise ValueError("Choose demo or live")
        self.mode = mode
        region = os.getenv("OKX_REGION", "global")
        if region not in HOSTS:
            raise ValueError("OKX_REGION must be global, us-au or eu")
        self.base = "https://" + HOSTS[region]
        self.opener = build_opener(NoRedirect)
        self.next_request = 0.0

    def _pace(self):
        time.sleep(max(0, self.next_request - time.monotonic()))
        self.next_request = time.monotonic() + .25

    def _request(self, path, *, demo=False, body=None, auth=False):
        raw = json.dumps(body, separators=(",", ":")).encode() if body is not None else None
        method = "GET" if raw is None else "POST"
        headers = {"Accept": "application/json", "User-Agent": "Ducker/1.0",
                   "Content-Type": "application/json"}
        if demo:
            headers["x-simulated-trading"] = "1"
        if auth:
            prefix = f"OKX_{self.mode.upper()}_"
            key, secret, phrase = (os.getenv(prefix + k) for k in ("API_KEY","SECRET","PASSPHRASE"))
            if not all((key, secret, phrase)):
                raise RuntimeError(f"Missing {prefix} credentials. See docs/CRYPTO.md")
            now = datetime.fromtimestamp(self.server_ms()/1000, timezone.utc)
            stamp = now.isoformat(timespec="milliseconds").replace("+00:00","Z")
            message = (stamp + method + path).encode() + (raw or b"")
            signature = base64.b64encode(hmac.digest(secret.encode(), message, "sha256")).decode()
            headers.update({"OK-ACCESS-KEY":key, "OK-ACCESS-PASSPHRASE":phrase,
                            "OK-ACCESS-TIMESTAMP":stamp, "OK-ACCESS-SIGN":signature})
        request = Request(self.base+path, data=raw, headers=headers, method=method)
        # Never replay a private request after a timeout or uncertain exchange response.
        attempts = 1 if auth or raw is not None else 4
        for n in range(attempts):
            self._pace()
            try:
                with self.opener.open(request, timeout=12) as response:
                    result = json.load(response)
            except HTTPError as exc:
                if n+1 == attempts or exc.code not in (429,500,502,503,504):
                    raise RuntimeError(f"OKX HTTP {exc.code} at {path.split('?')[0]}") from None
            except (URLError, TimeoutError, ConnectionError, json.JSONDecodeError):
                if n+1 == attempts:
                    raise RuntimeError("OKX transport error. Check order status before resubmitting.") from None
            else:
                code = str(result.get("code"))
                data = result.get("data") or []
                if code == "0" and all(str(row.get("sCode","0"))=="0"
                                       for row in data if isinstance(row,dict)):
                    return data
                if code not in ("50011","50040") or n+1 == attempts:
                    detail = data[0] if data and isinstance(data[0],dict) else {}
                    raise RuntimeError(f"OKX {code} {result.get('msg','')} "
                                       f"{detail.get('sCode','')} {detail.get('sMsg','')}")
            time.sleep(2**n)

    def server_ms(self):
        return int(self._request("/api/v5/public/time")[0]["ts"])

    def candles(self, symbol, end, limit):
        query = urlencode(dict(instId=symbol, bar="1m", after=end, limit=limit))
        return self._request("/api/v5/market/history-candles?" + query)

    def instrument(self, symbol):
        category = "SWAP" if symbol.endswith("-SWAP") else "SPOT"
        query = urlencode(dict(instType=category, instId=symbol))
        rows = self._request("/api/v5/public/instruments?"+query, demo=self.mode=="demo")
        if len(rows)!=1 or rows[0]["instId"]!=symbol or rows[0]["instType"]!=category:
            raise ValueError(f"Unknown instrument {symbol}")
        return rows[0]

    def balance(self):
        return self._request("/api/v5/account/balance", demo=self.mode=="demo", auth=True)

    def order(self, symbol, client_id):
        ref = order_ref(symbol, client_id)
        return self._request("/api/v5/trade/order?"+urlencode(ref), demo=self.mode=="demo", auth=True)

    def _trade(self, endpoint, payload, submit, confirm_live):
        if not submit:
            return dict(mode=self.mode, preview=True, request=payload)
        if self.mode == "live" and not confirm_live:
            raise ValueError("Live orders and cancellations require --submit --confirm-live")
        if self.mode == "demo" and confirm_live:
            raise ValueError("Do not use --confirm-live with demo")
        try:
            rows = self._request("/api/v5/trade/"+endpoint, body=payload,
                                 auth=True, demo=self.mode=="demo")
            if not rows or not rows[0].get("ordId"):
                raise RuntimeError("No exchange order ID in response")
        except (RuntimeError, OSError) as exc:
            raise RuntimeError(f"{exc} | Check {payload['instId']} clOrdId={payload['clOrdId']}") from None
        return dict(mode=self.mode, client_id=payload["clOrdId"], exchange=rows)

    def cancel(self, symbol, client_id, *, submit=False, confirm_live=False):
        return self._trade("cancel-order", order_ref(symbol,client_id), submit,confirm_live)

    def limit(self, symbol, side, size, price, *, submit=False, confirm_live=False):
        if side not in ("buy","sell") or symbol.endswith("-SWAP"):
            raise ValueError("Only spot buy and sell are enabled")
        info = self.instrument(symbol)
        if info["state"] != "live" or info["instType"] != "SPOT":
            raise ValueError("Spot instrument not open for trading")
        qty = amount(size, info["lotSz"])
        px = amount(price, info["tickSz"])
        if qty < Decimal(info["minSz"]):
            raise ValueError(f"Minimum size {info['minSz']}")
        payload = dict(instId=symbol,tdMode="cash",side=side,ordType="limit",
                       sz=format(qty,"f"),px=format(px,"f"),clOrdId=uuid.uuid4().hex)
        return self._trade("order", payload, submit,confirm_live)


def order_ref(symbol, client_id):
    if not re.fullmatch(r"[A-Za-z0-9]{1,32}", client_id) or symbol.endswith("-SWAP"):
        raise ValueError("Use a spot symbol and a valid clOrdId")
    return dict(instId=symbol, clOrdId=client_id)


def amount(text, step):
    if not re.fullmatch(r"[0-9]{1,18}(?:\.[0-9]{1,18})?", text):
        raise ValueError("Use a positive decimal string")
    value = Decimal(text)
    if value <= 0 or value % Decimal(step):
        raise ValueError(f"{text} must be a positive multiple of {step}")
    return value
