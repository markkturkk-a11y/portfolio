"""Shared bits of the MT5 adapter: venue, timeframes, server-time conversion."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytz
from nautilus_trader.model.data import BarType
from nautilus_trader.model.enums import BarAggregation
from nautilus_trader.model.identifiers import InstrumentId, Symbol, Venue

VENUE = Venue("MT5")

# (aggregation, step) -> (MetaTrader5 constant name, bar length in seconds).
# MN1 is left out: a month has no fixed length to stamp the bar close with.
TIMEFRAMES: dict[tuple[BarAggregation, int], tuple[str, int]] = {
    **{(BarAggregation.MINUTE, m): (f"TIMEFRAME_M{m}", 60 * m) for m in (1, 2, 3, 4, 5, 6, 10, 12, 15, 20, 30)},
    **{(BarAggregation.HOUR, h): (f"TIMEFRAME_H{h}", 3600 * h) for h in (1, 2, 3, 4, 6, 8, 12)},
    (BarAggregation.DAY, 1): ("TIMEFRAME_D1", 86400),
    (BarAggregation.WEEK, 1): ("TIMEFRAME_W1", 7 * 86400),
}


def instrument_id(symbol: str) -> InstrumentId:
    return InstrumentId(Symbol(symbol), VENUE)


def timeframe(bar_type: BarType) -> tuple[str, int]:
    spec = bar_type.spec
    tf = TIMEFRAMES.get((spec.aggregation, spec.step))
    if tf is None:
        raise ValueError(f"{bar_type}: MT5 has no timeframe for {spec.step}-{spec.aggregation}")
    return tf


class ServerTime:
    """MT5 reports every time (bars, ticks, deals) as the SERVER's wall clock
    written as if it were UTC epoch seconds. This converts those to real UTC.

    spec:
      "ny+7"          server clock = New York + 7h (the usual FX broker setup:
                      UTC+2 winter / UTC+3 summer, midnight = NY 17:00 close;
                      MetaQuotes-Demo works like this)
      "UTC+3", "UTC"  fixed offset
      "Europe/Athens" any IANA zone
    """

    def __init__(self, spec: str):
        self.spec = spec
        s = spec.strip()
        self._fixed: int | None = None
        self._tz = None
        self._shift = timedelta(0)
        if s.lower() == "ny+7":
            self._tz, self._shift = pytz.timezone("America/New_York"), timedelta(hours=7)
        elif s.upper().startswith("UTC"):
            rest = s[3:]
            self._fixed = int(float(rest) * 3600) if rest else 0
        else:
            self._tz = pytz.timezone(s)

    def to_utc_ns(self, server_secs: float) -> int:
        """Server-wall epoch seconds (may be fractional) -> UTC unix nanoseconds."""
        whole = int(server_secs)
        frac_ns = int(round((server_secs - whole) * 1e9))
        if self._fixed is not None:
            return (whole - self._fixed) * 1_000_000_000 + frac_ns
        wall = datetime(1970, 1, 1) + timedelta(seconds=whole) - self._shift
        utc = self._tz.localize(wall, is_dst=False).astimezone(timezone.utc)
        return int(utc.timestamp()) * 1_000_000_000 + frac_ns

    def utc_offset_secs(self, utc: datetime) -> int:
        """server wall - UTC, in seconds, at the given UTC instant."""
        if self._fixed is not None:
            return self._fixed
        local = utc.astimezone(self._tz)
        return int(local.utcoffset().total_seconds() + self._shift.total_seconds())

    def to_server_secs(self, utc_ns: int) -> int:
        """UTC unix nanoseconds -> server-wall epoch seconds (for MT5 date arguments)."""
        utc = datetime.fromtimestamp(utc_ns / 1e9, timezone.utc)
        return int(utc_ns // 1_000_000_000) + self.utc_offset_secs(utc)
