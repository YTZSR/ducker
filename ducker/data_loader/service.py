"""Provider-neutral orchestration."""
from datetime import date, timedelta
import time
from typing import Protocol
from ducker.data_loader.market import Stock, Batch
from ducker.data_loader.store import Store


class Provider(Protocol):
    name: str
    chunk_days: int

    def fetch(self, stock: Stock, start: date, end: date, now: int) -> Batch: ...


def sync(store: Store, provider: Provider, symbol: str, start: date, end: date,
         *, now=None):
    """Read exchange-local [start, end). Retry by rerunning the same range."""
    now = int(time.time()) if now is None else now
    stock = Stock.parse(symbol)
    if start >= end or end > stock.local(now).date() + timedelta(days=1):
        raise ValueError("Expected start < end, through today at most (exclusive end)")
    if provider.chunk_days <= 0:
        raise ValueError("Invalid provider chunk size")
    stats = dict(bars=0, missing=0, rejected=0, zero_volume=0)
    while start < end:
        stop = min(start + timedelta(days=provider.chunk_days), end)
        if any((start + timedelta(days=i)).weekday() < 5 for i in range((stop-start).days)):
            try:
                batch = provider.fetch(stock, start, stop, now)
                store.save(provider.name, stock, batch)
            except Exception as exc:
                raise RuntimeError(f"[{start}, {stop}): {exc}") from exc
            stats["bars"] += len(batch.bars)
            stats["missing"] += len(batch.expected) - len(batch.bars)
            stats["rejected"] += batch.rejected
            stats["zero_volume"] += sum(b.volume == 0 for b in batch.bars)
        start = stop
    if not stats["bars"]:
        raise ValueError("No valid completed minutes. Check symbol, trading days and provider history.")
    return stats
