"""Bring-your-own-data interface.

deal_lab needs exactly two frames per instrument and nothing else:

  entry frame  the timeframe decisions are taken on (m15, h1, h4, d1 ...)
  path frame   a finer timeframe used to resolve which barrier was touched
               first (typically m1-m15)

Both need columns ``ts, open, high, low, close`` and optionally ``volume``.
The contract for ``ts`` is strict, because every silent assumption about time
is a way to leak the future:

  * ``ts`` marks the bar OPEN. Close-stamped data is accepted with
    ``stamp="close"`` and shifted to open stamps; mixing the two conventions
    between the frames would hand the labeller one path bar of the future.
  * ``ts`` must carry a timezone. Naive timestamps are refused unless you say
    which zone they were recorded in (``tz="UTC"``, ``tz="Europe/Moscow"``).
    Integer epochs are UTC by definition. Everything is converted to UTC.
  * The entry bar length is measured (the most common spacing) or given as
    ``entry_bar_seconds``; it is never assumed to be one hour.

Gaps are expected and must stay gaps -- weekends, sessions, halts. The labeller
resolves horizons through the BAR INDEX, never by minute arithmetic, which is
what makes the same code correct on 24/5 FX, on an exchange calendar and on
24/7 crypto.

Where the data came from is not this package's concern. Load it however you
like and hand it over::

    from deal_lab import Dataset
    ds = Dataset(entry=h1_df, path=m10_df, symbol="SBER")

The hold-out is carved from the data itself and frozen on disk, because a
hold-out chosen after looking at results is not a hold-out.
"""
from __future__ import annotations

import hashlib
import json
import warnings
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import pandas as pd

from .labeller import bar_close_times, infer_bar_seconds

REQUIRED = ("ts", "open", "high", "low", "close")
OHLC = ("open", "high", "low", "close")


class DataError(ValueError):
    pass


class DataWarning(UserWarning):
    """The data was accepted, but something was changed or looks inconsistent."""


class HoldoutViolation(RuntimeError):
    """Raised when hold-out data is requested out of order or a second time."""


def _to_utc(ts: pd.Series, name: str, tz: str | None) -> pd.Series:
    """Parse timestamps into tz-aware UTC without ever guessing a zone."""
    if pd.api.types.is_bool_dtype(ts):
        raise DataError(f"{name}: ts is boolean")
    if pd.api.types.is_numeric_dtype(ts):
        # epoch numbers: UTC by definition; the unit follows from the magnitude
        mx = float(np.nanmax(np.abs(ts.to_numpy(np.float64)))) if len(ts) else 0.0
        unit = "s" if mx < 1e11 else "ms" if mx < 1e14 else "us" if mx < 1e17 else "ns"
        return pd.to_datetime(ts, unit=unit, utc=True)
    s = ts
    if not pd.api.types.is_datetime64_any_dtype(s):
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", FutureWarning)
            try:
                s = pd.to_datetime(ts)
            except (ValueError, TypeError):
                s = None
        if s is None or not pd.api.types.is_datetime64_any_dtype(s):
            # mixed UTC offsets (e.g. across DST) only parse straight into UTC;
            # the offsets themselves make that unambiguous
            s = pd.to_datetime(ts, utc=True)
    if s.dt.tz is None:
        if tz is None:
            raise DataError(
                f"{name}: timestamps carry no timezone. deal_lab never guesses: pass "
                f"tz='UTC' if they are UTC, or the zone they were recorded in "
                f"(e.g. tz='Europe/Moscow' or 'Europe/Athens' for MT5 server time).")
        try:
            s = s.dt.tz_localize(tz, ambiguous="infer", nonexistent="raise")
        except Exception as e:  # noqa: BLE001 - pandas raises several types here
            raise DataError(f"{name}: cannot place timestamps in {tz}: {e}") from e
    return s.dt.tz_convert("UTC")


def validate(df: pd.DataFrame, name: str, tz: str | None = None,
             stamp: str = "open", bar_seconds: int | None = None) -> pd.DataFrame:
    """Check and normalise one frame: UTC open stamps, sorted, unique, finite."""
    missing = [c for c in REQUIRED if c not in df.columns]
    if missing:
        raise DataError(f"{name}: missing columns {missing}")
    if stamp not in ("open", "close"):
        raise DataError(f"{name}: stamp must be 'open' or 'close', not {stamp!r}")
    out = df.reset_index(drop=True).copy()
    naive_local = tz is not None and not _is_aware(out["ts"])
    if naive_local:
        # 'infer' resolves repeated wall-clock hours by order: parse, then sort
        out["ts"] = pd.to_datetime(out["ts"])
        out = out.sort_values("ts", kind="stable").reset_index(drop=True)
    out["ts"] = _to_utc(out["ts"], name, tz)
    out = out.sort_values("ts", kind="stable").reset_index(drop=True)

    dup = out["ts"].duplicated()
    if dup.any():
        warnings.warn(f"{name}: {int(dup.sum())} duplicate timestamps dropped "
                      f"(first kept)", DataWarning, stacklevel=3)
        out = out[~dup].reset_index(drop=True)

    for c in OHLC:
        out[c] = pd.to_numeric(out[c], errors="raise").astype(np.float64)
    if "volume" not in out:
        out["volume"] = 1.0
    out["volume"] = pd.to_numeric(out["volume"], errors="coerce").astype(np.float64)

    finite = np.isfinite(out[list(OHLC)].to_numpy()).all(axis=1)
    if not finite.all():
        warnings.warn(f"{name}: {int((~finite).sum())} bars with missing or "
                      f"infinite prices dropped; they become gaps", DataWarning,
                      stacklevel=3)
        out = out[finite].reset_index(drop=True)

    bad = ((out["high"] < out["low"]) | (out["high"] < out["open"])
           | (out["high"] < out["close"]) | (out["low"] > out["open"])
           | (out["low"] > out["close"]))
    if bad.any():
        raise DataError(f"{name}: {int(bad.sum())} bars violate high/low bounds")

    if stamp == "close" and len(out) > 1:
        bs = bar_seconds or infer_bar_seconds(out["ts"])
        out["ts"] = out["ts"] - pd.Timedelta(seconds=int(bs))
    return out[["ts", "open", "high", "low", "close", "volume"]]


def _is_aware(ts: pd.Series) -> bool:
    if pd.api.types.is_numeric_dtype(ts):
        return True
    if pd.api.types.is_datetime64_any_dtype(ts):
        return ts.dt.tz is not None
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            p = pd.to_datetime(ts.iloc[:5])
        return p.dt.tz is not None
    except (ValueError, TypeError):
        return True        # mixed offsets: every value carries one


def frame_hash(df: pd.DataFrame) -> str:
    """SHA-256 of timestamps (as int64 ns, whatever the stored resolution) and prices."""
    h = hashlib.sha256()
    ns = df["ts"].dt.tz_convert("UTC").dt.tz_localize(None).to_numpy(dtype="datetime64[ns]")
    h.update(ns.astype(np.int64).tobytes())
    for c in OHLC:
        h.update(np.ascontiguousarray(df[c].to_numpy(np.float64)).tobytes())
    return h.hexdigest()


@dataclass
class Dataset:
    """One instrument: an entry frame, a path frame, and their integrity hashes.

    ``tz``                zone of NAIVE timestamps (aware ones are converted)
    ``stamp``             what ``ts`` marks: ``"open"`` (default) or ``"close"``;
                          a pair ``("open", "close")`` sets entry and path apart
    ``entry_bar_seconds`` nominal entry bar length; measured when ``None``
    ``check_alignment``   warn when the path does not reproduce the entry bars
    """

    entry: pd.DataFrame
    path: pd.DataFrame
    symbol: str
    meta: dict = field(default_factory=dict)
    tz: str | None = None
    stamp: str | tuple = "open"
    entry_bar_seconds: int | None = None
    check_alignment: bool = True

    def __post_init__(self):
        e_stamp, p_stamp = ((self.stamp, self.stamp) if isinstance(self.stamp, str)
                            else tuple(self.stamp))
        self.entry = validate(self.entry, f"{self.symbol}.entry", self.tz, e_stamp,
                              self.entry_bar_seconds)
        self.path = validate(self.path, f"{self.symbol}.path", self.tz, p_stamp)
        self.stamp = "open"                 # both frames are open-stamped from here on
        if len(self.entry) == 0 or len(self.path) == 0:
            raise DataError(f"{self.symbol}: empty frame after validation")
        if len(self.path) < len(self.entry):
            raise DataError(
                f"{self.symbol}: path frame ({len(self.path):,} bars) is coarser "
                f"than the entry frame ({len(self.entry):,}). The path must be "
                f"the FINER timeframe -- it exists to resolve intra-bar order.")
        if self.entry_bar_seconds is None:
            self.entry_bar_seconds = (infer_bar_seconds(self.entry["ts"])
                                      if len(self.entry) > 1 else 3600)
        # entries can only be labelled where the path covers them
        first = self.path["ts"].iloc[0]
        self.entry = self.entry[self.entry["ts"] >= first].reset_index(drop=True)
        if len(self.entry) == 0:
            raise DataError(
                f"{self.symbol}: no entry bars covered by the path window")
        self.meta.setdefault("entry_sha", frame_hash(self.entry))
        self.meta.setdefault("path_sha", frame_hash(self.path))
        if self.check_alignment and len(self.entry) > 50:
            self._warn_on_misalignment()

    # ---- constructors --------------------------------------------------
    @classmethod
    def from_csv(cls, entry_csv, path_csv, symbol: str, **kw) -> Dataset:
        return cls(pd.read_csv(entry_csv), pd.read_csv(path_csv), symbol, **kw)

    @classmethod
    def from_npz(cls, entry_npz, path_npz, symbol: str, **kw) -> Dataset:
        def load(p):
            z = np.load(p)
            ts = z["ts"]
            ts = (pd.to_datetime(ts, unit="s", utc=True)
                  if np.issubdtype(ts.dtype, np.integer)
                  else pd.to_datetime(ts, utc=True))
            cols = {k: z[k] for k in OHLC if k in z}
            vol = z["volume"] if "volume" in z else np.ones(len(ts))
            return pd.DataFrame({"ts": ts, **cols, "volume": vol})

        return cls(load(entry_npz), load(path_npz), symbol, **kw)

    def _slice(self, entry: pd.DataFrame, path: pd.DataFrame) -> Dataset:
        """A sub-window of this dataset, with the same settings and provenance."""
        return Dataset(entry, path, self.symbol, dict(self.meta),
                       entry_bar_seconds=self.entry_bar_seconds,
                       check_alignment=False)

    # ---- derived facts -------------------------------------------------
    @property
    def bar_seconds(self) -> int:
        """Nominal entry bar length in seconds."""
        return int(self.entry_bar_seconds)

    @property
    def sub_per_entry(self) -> int:
        """Path bars per entry bar, measured rather than assumed."""
        p = self.path["ts"].diff().dt.total_seconds().median()
        if not (p > 0):
            raise DataError(f"{self.symbol}: cannot infer bar spacing")
        return max(int(round(self.bar_seconds / p)), 1)

    def calendar(self) -> dict:
        """Describe the trading calendar, so its irregularity is on the record."""
        gaps = self.entry["ts"].diff().dt.total_seconds().div(3600).dropna()
        return {
            "symbol": self.symbol,
            "entry_bars": int(len(self.entry)),
            "path_bars": int(len(self.path)),
            "entry_bar_seconds": self.bar_seconds,
            "sub_per_entry": self.sub_per_entry,
            "span_years": round((self.entry["ts"].iloc[-1]
                                 - self.entry["ts"].iloc[0]).days / 365.25, 2),
            "median_gap_h": float(gaps.median()) if len(gaps) else float("nan"),
            "gaps_over_12h_pct": float(100 * (gaps > 12).mean()) if len(gaps) else 0.0,
        }

    def alignment(self, sample: int = 1000, shifts=(-1, 0, 1)) -> dict:
        """Does the path reproduce the entry bars, and with which stamping?

        For a sample of entry bars, the path bars inside [open, close) should
        give back the entry bar's high and low. Shifting that window by one
        path bar either way shows which layout fits: the right one is shift 0.
        A best fit at -1 or +1 means one frame is stamped at bar close and the
        other at bar open -- a one-bar look into the future for the labeller.
        """
        e_ts = self.entry["ts"].to_numpy(dtype="datetime64[s]").astype(np.int64)
        e_cl = bar_close_times(e_ts, self.bar_seconds)
        p_ts = self.path["ts"].to_numpy(dtype="datetime64[s]").astype(np.int64)
        ph, pl = self.path["high"].to_numpy(), self.path["low"].to_numpy()
        eh, el = self.entry["high"].to_numpy(), self.entry["low"].to_numpy()
        step = int(np.median(np.diff(p_ts))) if len(p_ts) > 1 else 0
        pick = np.unique(np.linspace(0, len(e_ts) - 1, min(sample, len(e_ts))).astype(int))
        tol = 1e-9 * np.maximum(np.abs(eh[pick]), 1.0)
        rates = {}
        for s in shifts:
            lo = np.searchsorted(p_ts, e_ts[pick] + s * step, side="left")
            hi = np.searchsorted(p_ts, e_cl[pick] + s * step, side="left")
            hit, seen = 0, 0
            for j, (a, b) in enumerate(zip(lo, hi, strict=True)):
                if b <= a:
                    continue
                seen += 1
                if (abs(ph[a:b].max() - eh[pick[j]]) <= tol[j]
                        and abs(pl[a:b].min() - el[pick[j]]) <= tol[j]):
                    hit += 1
            rates[int(s)] = hit / seen if seen else float("nan")
        finite = {k: v for k, v in rates.items() if v == v}
        best = max(finite, key=finite.get) if finite else 0
        return {"match_rate": rates, "best_shift": int(best),
                "bar_seconds": self.bar_seconds, "path_step_seconds": step}

    def _warn_on_misalignment(self) -> None:
        a = self.alignment(sample=400)
        r = a["match_rate"]
        r0 = r.get(0, float("nan"))
        if a["best_shift"] != 0 and r[a["best_shift"]] > (r0 if r0 == r0 else 0) + 0.2:
            warnings.warn(
                f"{self.symbol}: the entry bars match the path best when shifted by "
                f"{a['best_shift']:+d} path bar(s) ({r[a['best_shift']]:.0%} vs "
                f"{r0:.0%} unshifted). One frame is probably stamped at bar close "
                f"and the other at bar open -- set stamp=('open', 'close') or the "
                f"reverse. Measured as is, every label sees one path bar of the "
                f"future (or of the past).", DataWarning, stacklevel=3)
        elif r0 == r0 and r0 < 0.5:
            warnings.warn(
                f"{self.symbol}: only {r0:.0%} of entry bars are reproduced by the "
                f"path bars inside them (bar length {self.bar_seconds}s). Check that "
                f"both frames come from the same feed, that ts marks the bar open, "
                f"and the entry bar length (entry_bar_seconds).", DataWarning,
                stacklevel=3)


class Holdout:
    """A confirmation window, frozen on disk and locked in code.

    Carved BEFORE anything is measured, at ONE calendar boundary shared by every
    symbol: otherwise one symbol's research window would run through another's
    hold-out, and a common effect would leak across. ``research()`` is the only
    slice a study may use and refuses if that slice has changed since the carve;
    ``confirmation()`` refuses to load until a cell has been pre-registered, and
    opens once per symbol (every opening is written to the lock).
    """

    def __init__(self, path):
        self.path = Path(path)
        self._d = (json.loads(self.path.read_text(encoding="utf-8"))
                   if self.path.exists()
                   else {"symbols": {}, "preregistered_cell": None})
        self._d.setdefault("symbols", {})
        self._d.setdefault("preregistered_cell", None)

    @property
    def boundary(self) -> pd.Timestamp | None:
        b = self._d.get("boundary")
        if b is None and self._d["symbols"]:
            # lock written by 1.0: per-symbol boundaries; new symbols take the
            # earliest, so no research window enters an existing hold-out
            b = min(r["research_end"] for r in self._d["symbols"].values())
        return pd.Timestamp(b) if b is not None else None

    def carve(self, ds: Dataset, months: int = 12, boundary=None) -> dict:
        if ds.symbol in self._d["symbols"]:
            return self._d["symbols"][ds.symbol]          # never re-carve
        b = self.boundary
        if b is None:
            b = (pd.Timestamp(boundary) if boundary is not None
                 else ds.entry["ts"].iloc[-1] - pd.DateOffset(months=months))
            if b.tzinfo is None:
                b = b.tz_localize("UTC")
            self._d["boundary"] = str(b)
            self._d["months"] = months
        last = ds.entry["ts"].iloc[-1]
        research = ds.entry[ds.entry["ts"] < b]
        rec = {"research_end": str(b), "holdout_end": str(last),
               "months": self._d.get("months", months),
               "research_bars": int(len(research)),
               "holdout_bars": int((ds.entry["ts"] >= b).sum()),
               "entry_sha": ds.meta["entry_sha"],
               "research_sha": frame_hash(research)}
        if rec["holdout_bars"] == 0:
            warnings.warn(f"{ds.symbol}: data ends before the common hold-out "
                          f"boundary {b}; this symbol has no hold-out", DataWarning,
                          stacklevel=2)
        self._d["symbols"][ds.symbol] = rec
        self._save()
        return rec

    def _rec(self, ds: Dataset) -> dict:
        rec = self._d["symbols"].get(ds.symbol)
        if rec is None:
            raise HoldoutViolation(
                f"{ds.symbol}: no hold-out carved. Carve it before anything is "
                f"measured (Study.carve_holdout or Holdout.carve).")
        return rec

    def research(self, ds: Dataset) -> Dataset:
        rec = self._rec(ds)
        end = pd.Timestamp(rec["research_end"])
        entry = ds.entry[ds.entry["ts"] < end]
        sha = rec.get("research_sha")
        if sha is not None and frame_hash(entry) != sha:
            raise DataError(
                f"{ds.symbol}: the research window (before {end}) differs from the "
                f"data it was carved on. Appending newer bars is fine; revised or "
                f"different history is not. Start a new workdir for new data.")
        return ds._slice(entry, ds.path[ds.path["ts"] < end])

    def confirmation(self, ds: Dataset, again: bool = False) -> Dataset:
        if self._d.get("preregistered_cell") is None:
            raise HoldoutViolation(
                "Hold-out is locked: no pre-registered cell. Select the cell on "
                "research folds, call preregister(), then evaluate ONCE.")
        rec = self._rec(ds)
        opened = rec.setdefault("confirmation_opened", [])
        if opened and not again:
            raise HoldoutViolation(
                f"{ds.symbol}: the hold-out was already opened at {opened[0]}. It is "
                f"evaluated once. again=True reopens it, and the lock records that.")
        opened.append(pd.Timestamp.now(tz="UTC").isoformat(timespec="seconds"))
        self._save()
        end = pd.Timestamp(rec["research_end"])
        return ds._slice(ds.entry[ds.entry["ts"] >= end],
                         ds.path[ds.path["ts"] >= end])

    def preregister(self, cell: dict) -> None:
        if self._d.get("preregistered_cell") is not None:
            raise RuntimeError(
                f"already pre-registered: {self._d['preregistered_cell']}")
        self._d["preregistered_cell"] = cell
        self._save()

    @property
    def preregistered(self):
        return self._d.get("preregistered_cell")

    def _save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self._d, indent=2), encoding="utf-8")
