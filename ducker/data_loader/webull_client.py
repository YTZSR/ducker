"""Webull Hong Kong OpenAPI. The SDK and environment credentials are optional."""
import hashlib
import io
import logging
import os

from ducker.paths import DATA_DIR


def connect(mode, trading=False):
    if mode not in ("paper", "live"):
        raise ValueError("Invalid Webull environment")
    prefix = "WEBULL_SANDBOX_" if mode == "paper" else "WEBULL_LIVE_"
    key, secret = (os.getenv(prefix + item) for item in ("APP_KEY", "APP_SECRET"))
    if not key or not secret:
        raise ValueError("Set " + prefix + "APP_KEY and " + prefix + "APP_SECRET")
    try:
        from webull.core.client import ApiClient
        from webull.data.data_client import DataClient
        from webull.trade.trade_client import TradeClient
    except ImportError:
        raise RuntimeError("Install requirements-webull.txt in an isolated environment") from None
    client = ApiClient(key, secret, "hk", verify=True, auto_retry=False,
                       connect_timeout=5, timeout=12)
    endpoint = "api.sandbox.webull.hk" if mode == "paper" else "api.webull.hk"
    client.add_endpoint("hk", endpoint)
    # Never use the SDK default shared token.txt in the working tree.
    directory = DATA_DIR / "private" / "webull" / mode / hashlib.sha256(key.encode()).hexdigest()[:20]
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    client.set_token_dir(str(directory))
    client.set_stream_logger(log_level=logging.CRITICAL, stream=io.StringIO())
    try:
        return TradeClient(client) if trading else DataClient(client).market_data
    except Exception:
        raise RuntimeError("Webull authentication failed. Check the environment, credentials and app 2FA.") from None


def request(method, *args, **kwargs):
    try:
        response = method(*args, **kwargs)
        if response.status_code == 200:
            return response.json()
        reason = "HTTP " + str(response.status_code)
    except Exception as exc:
        # SDK exceptions may carry request headers, tokens and account data.
        reason = type(exc).__name__
    name = getattr(method, "__name__", "request")
    raise RuntimeError(f"Webull {name} failed ({reason}). Reconcile orders before retrying.")
