"""Exchange-local conventions. All timestamps used as keys are UTC epoch seconds."""
from dataclasses import dataclass, field
from datetime import date, datetime, time
import re
from zoneinfo import ZoneInfo

# Regular minutes, left inclusive and right exclusive. Closing auctions excluded.
_MAINLAND = ("Asia/Shanghai", "CNY", ((570, 690), (780, 900)))
MARKETS = {
    "SH": _MAINLAND,
    "SZ": _MAINLAND,
    "HK": ("Asia/Hong_Kong", "HKD", ((570, 720), (780, 960))),
    "US": ("America/New_York", "USD", ((570, 960),)),
}


@dataclass(frozen=True)
class Stock:
    market: str
    code: str

    @classmethod
    def parse(cls, text: str):
        text = text.strip().upper()
        prefix, _, code = text.partition(".")
        if prefix in ("SH", "SZ") and re.fullmatch("[0-9]{6}", code):
            return cls(prefix, code)
        if prefix == "HK" and re.fullmatch("[0-9]{1,5}", code):
            return cls(prefix, code.zfill(5))
        if prefix != "US":
            code = text
        if re.fullmatch("[A-Z]{1,6}([.-][A-Z])?", code):
            return cls("US", code.replace(".", "-"))
        raise ValueError(f"Invalid symbol {text!r}, use SH.600519 SZ.000001 HK.00700 US.AAPL")

    @property
    def symbol(self):
        return f"{self.market}.{self.code}"

    @property
    def zone(self):
        return ZoneInfo(MARKETS[self.market][0])

    @property
    def currency(self):
        return MARKETS[self.market][1]

    def local(self, ts: int):
        return datetime.fromtimestamp(ts, self.zone)

    def midnight(self, day: date):
        return int(datetime.combine(day, time.min, self.zone).timestamp())

    def minutes(self, day: date):
        if day.weekday() >= 5:
            return
        base = self.midnight(day)
        for start, end in MARKETS[self.market][2]:
            for m in range(start, end):
                yield base + m * 60


@dataclass(frozen=True)
class Bar:
    ts: int
    open: float
    high: float
    low: float
    close: float
    volume: int | float


@dataclass
class Batch:
    bars: list[Bar]
    expected: set[int]
    rejected: int = 0
    closed: set[int] = field(default_factory=set)
