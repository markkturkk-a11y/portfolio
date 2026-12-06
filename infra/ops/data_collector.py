"""Standalone process: backfills the maximum available M1 history for
EURUSD/XAUUSD/XAGUSD, then keeps each symbol's CSV current in real time.
Never records a bar that hasn't fully closed. Fully resumable -- a symbol
with an existing CSV resumes from its last saved bar; a symbol without one
gets a full backfill.
"""
from __future__ import annotations

import sys
import time
import signal
from datetime import datetime, timezone, timedelta
from pathlib import Path

import pandas as pd

try:
    import MetaTrader5 as mt5
except ImportError:
    print("ERROR: MetaTrader5 not installed.")
    sys.exit(1)

DATA_DIR = Path(__file__).parent / "data"
LOG_DIR = Path(__file__).parent / "logs"

SYMBOLS = ["EURUSD", "XAUUSD", "XAGUSD"]
TIMEFRAME = mt5.TIMEFRAME_M1
CSV_COLUMNS = ["time", "open", "high", "low", "close", "volume", "spread", "real_volume"]

POLL_INTERVAL_SECONDS = 15
CATCHUP_BAR_COUNT = 10
BACKFILL_CHUNK_DAYS = 30
BACKFILL_EMPTY_CHUNK_LIMIT = 2

state = {"running": True}
_last_saved_cache: dict[str, datetime | None] = {}


def csv_path(symbol: str) -> Path:
    return DATA_DIR / f"{symbol}_M1.csv"


def last_saved_time(symbol: str) -> datetime | None:
    path = csv_path(symbol)
    if not path.exists():
        return None
    df = pd.read_csv(path)
    if len(df) == 0:
        return None
    return pd.to_datetime(df["time"].iloc[-1], utc=True).to_pydatetime()


def get_last_saved(symbol: str) -> datetime | None:
    """In-memory cached version of last_saved_time -- avoids re-reading the
    whole CSV from disk every poll cycle. Reads disk at most once per
    symbol per process (first lookup); every append updates the cache via
    set_last_saved so later lookups never touch disk again."""
    if symbol not in _last_saved_cache:
        _last_saved_cache[symbol] = last_saved_time(symbol)
    return _last_saved_cache[symbol]


def set_last_saved(symbol: str, when: datetime) -> None:
    _last_saved_cache[symbol] = when


def server_now(symbol: str) -> datetime:
    """Current time in the same clock domain MT5 stamps bar `time` values
    in. MT5 bar timestamps reflect the broker's server clock, not
    necessarily true UTC -- comparing them against datetime.now(timezone.utc)
    directly silently breaks the closed-bar check whenever the server clock
    is offset from UTC (this broker's is, by +3h). Deriving "now" from a
    live tick keeps both sides of every comparison in the same clock."""
    tick = mt5.symbol_info_tick(symbol)
    if tick is None:
        raise RuntimeError(f"No tick data available yet for {symbol}")
    return datetime.fromtimestamp(tick.time, tz=timezone.utc)


def filter_closed_new_bars(df: pd.DataFrame, now: datetime, last_saved: datetime | None) -> pd.DataFrame:
    if len(df) == 0:
        return df
    closed = df["time"] + pd.Timedelta(seconds=60) <= now
    if last_saved is not None:
        mask = closed & (df["time"] > last_saved)
    else:
        mask = closed
    return df[mask].reset_index(drop=True)


def rates_to_df(rates) -> pd.DataFrame:
    if rates is None or len(rates) == 0:
        return pd.DataFrame(columns=CSV_COLUMNS)
    df = pd.DataFrame(rates)
    df["time"] = pd.to_datetime(df["time"], unit="s", utc=True)
    df.rename(columns={"tick_volume": "volume"}, inplace=True)
    return df[CSV_COLUMNS]


def fetch_backfill(symbol: str, now: datetime | None = None) -> pd.DataFrame:
    """Walk backward from `now` in BACKFILL_CHUNK_DAYS chunks, stopping
    after BACKFILL_EMPTY_CHUNK_LIMIT consecutive empty chunks (that many
    fully-empty chunks means we've gone past the start of the broker's
    available history -- a single weekend gap can't produce one, since a
    30-day window always spans real trading days). The most recent chunk's
    window ends at `now`, so it can include the currently-forming bar --
    filter_closed_new_bars strips anything not yet closed before returning."""
    if now is None:
        now = server_now(symbol)

    chunk_end = now
    empty_streak = 0
    frames = []
    while empty_streak < BACKFILL_EMPTY_CHUNK_LIMIT:
        chunk_start = chunk_end - timedelta(days=BACKFILL_CHUNK_DAYS)
        rates = mt5.copy_rates_range(symbol, TIMEFRAME, chunk_start, chunk_end)
        df = rates_to_df(rates)
        if len(df) == 0:
            empty_streak += 1
        else:
            empty_streak = 0
            frames.append(df)
        chunk_end = chunk_start

    if not frames:
        return pd.DataFrame(columns=CSV_COLUMNS)

    full = pd.concat(frames, ignore_index=True)
    full.drop_duplicates(subset=["time"], inplace=True)
    full.sort_values("time", inplace=True)
    full.reset_index(drop=True, inplace=True)
    full = filter_closed_new_bars(full, now, last_saved=None)
    return full


def save_initial(symbol: str, df: pd.DataFrame) -> None:
    DATA_DIR.mkdir(exist_ok=True)
    df.to_csv(csv_path(symbol), index=False)


def backfill_if_needed(symbol: str) -> None:
    if csv_path(symbol).exists():
        return
    df = fetch_backfill(symbol)
    if len(df) == 0:
        log(f"[{symbol}] Backfill returned no data yet, will retry on next start")
        return
    save_initial(symbol, df)
    set_last_saved(symbol, df["time"].iloc[-1].to_pydatetime())


def append_new_bars(symbol: str, df: pd.DataFrame) -> None:
    if len(df) == 0:
        return
    path = csv_path(symbol)
    df.to_csv(path, mode="a", header=not path.exists(), index=False)


def catch_up(symbol: str, now: datetime | None = None) -> None:
    if now is None:
        now = server_now(symbol)
    last_saved = get_last_saved(symbol)
    rates = mt5.copy_rates_from_pos(symbol, TIMEFRAME, 0, CATCHUP_BAR_COUNT)
    df = rates_to_df(rates)
    new_bars = filter_closed_new_bars(df, now, last_saved)
    if len(new_bars) > 0:
        append_new_bars(symbol, new_bars)
        set_last_saved(symbol, new_bars["time"].iloc[-1].to_pydatetime())
        log(f"[{symbol}] Appended {len(new_bars)} new bar(s), latest: {new_bars['time'].iloc[-1]}")


def log(msg: str) -> None:
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    line = f"[{ts}] {msg}"
    print(line, flush=True)
    LOG_DIR.mkdir(exist_ok=True)
    with open(LOG_DIR / f"data_collector_{datetime.now(timezone.utc).strftime('%Y-%m-%d')}.log", "a", encoding="utf-8") as f:
        f.write(line + "\n")
        f.flush()


def main():
    log("=== M1 Data Collector Starting ===")
    if not mt5.initialize():
        log(f"MT5 init failed: {mt5.last_error()}")
        sys.exit(1)

    for symbol in SYMBOLS:
        info = mt5.symbol_info(symbol)
        if info and not info.visible:
            mt5.symbol_select(symbol, True)
        try:
            backfill_if_needed(symbol)
            log(f"[{symbol}] Ready (last saved: {last_saved_time(symbol)})")
        except Exception as e:
            log(f"[{symbol}] Backfill failed: {e}")

    while state["running"]:
        for symbol in SYMBOLS:
            if not csv_path(symbol).exists():
                continue
            try:
                catch_up(symbol)
            except Exception as e:
                log(f"[{symbol}] Catch-up failed: {e}")
        time.sleep(POLL_INTERVAL_SECONDS)

    log("=== SHUTDOWN ===")
    mt5.shutdown()


if __name__ == "__main__":
    signal.signal(signal.SIGINT, lambda *_: state.update({"running": False}))
    main()
