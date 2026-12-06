"""Run feature_lab and deal_lab on any time series, without changing either package.

Both packages were written for prices. Their statistics were not: a rank
correlation, a block permutation, walk-forward folds with an embargo, a block
bootstrap and a false-discovery correction do not care whether a column holds
EURUSD closes, daily bike rentals or a cafe's covers. What is price-specific is
only the plumbing around them: the OHLCV frame they expect, the target
(log return of ``close``), the cost model (spread and commission) and a few
defaults sized for hourly bars.

This module replaces exactly that plumbing and nothing else:

* ``series_frame``     any (ts, value[, other columns]) table -> the OHLCV-shaped
                       frame both packages expect; extra columns are kept so a
                       feature can read them (weather, holidays, price lists).
* ``OUTCOMES``         generic outcome-after-horizon definitions; feature_lab's
                       own ``forward_return`` is one of them ("log_growth").
* ``check_series``     feature_lab's frozen ``check_feature`` (leakage proof,
                       IC, embargoed folds, block permutation, verdict) with the
                       target swapped for any outcome, plus the batch BH step of
                       ``featurecheck full`` without the parquet loader.
* ``plant_effect`` and ``power_curve``
                       the "finds an effect that is there" calibration for a
                       generic series: how strong a driver must be before this
                       much history can see it.
* ``decision_record`` and ``audit_decisions``
                       a decision rule ("act when ...") turned into one payoff
                       per non-overlapping decision, net of the cost of acting,
                       and read by deal_lab's trade audit, whose verdict can say
                       "too few decisions to tell".
* ``series_dataset``   a fine-grained positive series -> deal_lab ``Dataset``
                       (entry = coarse periods, path = the fine series), so the
                       full Study (hold-out, sign-flip null, power curve,
                       effective directions, UNDERPOWERED) runs unchanged.

Nothing under ``packages/`` is edited. The single intervention in package
behaviour is ``_target_swapped``: for the duration of one call it rebinds the
name ``forward_return`` inside ``feature_lab.check``, so the rest of
``check_feature`` runs line for line as shipped.
"""
from __future__ import annotations

import contextlib
import sys
from pathlib import Path
from typing import Callable

import numpy as np
import pandas as pd

_REPO = Path(__file__).resolve().parent.parent
for _p in (_REPO / "packages" / "feature_lab", _REPO / "packages" / "deal_lab" / "src"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import feature_lab.check as _flc                      # noqa: E402
from feature_lab.check import check_feature           # noqa: E402
from feature_lab.config import load_config            # noqa: E402
from feature_lab.contract import Feature              # noqa: E402
from feature_lab.stats import (benjamini_hochberg,    # noqa: E402
                               block_permutation_pvalue)
from feature_lab.target import forward_return         # noqa: E402

from deal_lab import audit as _audit                  # noqa: E402
from deal_lab.data import Dataset                     # noqa: E402

# ---------------------------------------------------------------------------
# 1. data: any series -> the frame the packages expect
# ---------------------------------------------------------------------------


def series_frame(df: pd.DataFrame, ts: str, value: str, symbol: str = "SERIES",
                 tz: str = "UTC", keep: list[str] | None = None) -> pd.DataFrame:
    """A (ts, value) table as a degenerate OHLCV frame: open=high=low=close=value.

    ``symbol`` must not be "EURUSD" (feature_lab would bucket hours as FX
    sessions). Extra columns in ``keep`` (all others by default) ride along
    for features to read. They must be KNOWN AT THE END OF ROW t: same-day
    weather observed by closing time is fine for a horizon >= 1, a forecast
    issued later is not. feature_lab's leakage proof checks that compute()
    reads no later ROW; it cannot know when a column's value became known.
    """
    if symbol == "EURUSD":
        raise ValueError("pick another symbol: EURUSD switches on FX session buckets")
    out = pd.DataFrame({"ts": pd.to_datetime(df[ts])})
    out["ts"] = (out["ts"].dt.tz_localize(tz) if out["ts"].dt.tz is None
                 else out["ts"]).dt.tz_convert("UTC")
    v = pd.to_numeric(df[value], errors="raise").astype(float).to_numpy()
    for c in ("open", "high", "low", "close"):
        out[c] = v
    out["volume"] = 0.0
    out["symbol"] = symbol
    extra = keep if keep is not None else [c for c in df.columns if c not in (ts, value)]
    for c in extra:
        out[c] = df[c].to_numpy()
    out = out.sort_values("ts").drop_duplicates("ts").reset_index(drop=True)
    return out


# ---------------------------------------------------------------------------
# 2. outcomes: what "the future" means for a generic series
# ---------------------------------------------------------------------------


def _named(s: np.ndarray, df: pd.DataFrame, name: str) -> pd.Series:
    return pd.Series(s, index=df.index, name=name)


def outcome_log_growth(df, h):
    """feature_lab's own target: log(y[t+h] / y[t]). Needs y > 0."""
    return forward_return(df, h)


def outcome_change(df, h):
    """y[t+h] - y[t]: works for zero and negative values."""
    c = df["close"].astype(float)
    return _named((c.shift(-h) - c).to_numpy(), df, f"chg_{h}")


def outcome_mean_ahead(df, h):
    """mean(y[t+1..t+h]) - y[t]: the average level over the next h periods
    against today, the natural target for "will next week be busier"."""
    c = df["close"].astype(float)
    ahead = c[::-1].rolling(h, min_periods=h).mean()[::-1].shift(-1)
    return _named((ahead - c).to_numpy(), df, f"mean_ahead_{h}")


def outcome_vs_seasonal(df, h, season: int = 7):
    """log(y[t+h] / y[t+h-season]): growth against the same weekday a season
    earlier, so a weekly cycle does not pose as a signal."""
    c = np.log(df["close"].astype(float))
    return _named((c.shift(-h) - c.shift(-h + season)).to_numpy(), df, f"seas_{h}")


OUTCOMES: dict[str, Callable[[pd.DataFrame, int], pd.Series]] = {
    "log_growth": outcome_log_growth,
    "change": outcome_change,
    "mean_ahead": outcome_mean_ahead,
    "vs_seasonal": outcome_vs_seasonal,
}


def general_config(horizons=(1, 7, 28), block: int = 28, embargo: int = 28,
                   folds: int = 8, permutation_n: int = 500,
                   leak_samples: int = 1000, **override) -> dict:
    """feature_lab's ``full`` config with bar counts re-sized for the series.

    The shipped defaults (horizons 1/4/24, block and embargo 24) are hours.
    For daily data, horizons of a day/week/month and a block of four weeks
    play the same roles. Thresholds (alpha, ic_min, sign consistency ...)
    are kept as shipped.
    """
    cfg = load_config("full")
    cfg.update(horizons=list(horizons), block=block, embargo=embargo,
               folds=folds, permutation_n=permutation_n, leak_samples=leak_samples)
    cfg.update(override)
    return cfg


# ---------------------------------------------------------------------------
# 3. feature_lab on a generic outcome
# ---------------------------------------------------------------------------


@contextlib.contextmanager
def _target_swapped(fn):
    """Rebind ``forward_return`` inside feature_lab.check for one call."""
    original = _flc.forward_return
    _flc.forward_return = fn
    try:
        yield
    finally:
        _flc.forward_return = original


def make_feature(name: str, compute: Callable, kind: str = "continuous",
                 warmup: int = 0, seed: int | None = 0) -> Feature:
    return Feature(name, kind, warmup, seed, compute)


def column_feature(col: str, kind: str = "continuous", lag: int = 0) -> Feature:
    """A feature that is just a column of the frame, optionally lagged."""
    def compute(df):
        return df[col].astype(float).shift(lag) if lag else df[col].astype(float)
    return make_feature(f"{col}" + (f"_lag{lag}" if lag else ""), compute, kind, lag)


def check_series(features: list[Feature], df: pd.DataFrame, config: dict,
                 outcome: str | Callable = "log_growth",
                 reference: pd.DataFrame | None = None):
    """``featurecheck full`` for a list of features on any series.

    Mirrors cli.run_check: block-permutation p-values per horizon, BH across
    the batch, then the shipped check_feature (leakage proof, folds, regimes,
    redundancy, verdict) with the target swapped for ``outcome``.
    """
    fn = OUTCOMES[outcome] if isinstance(outcome, str) else outcome
    fdr = {f.name: None for f in features}
    if config["permutation_n"] > 0:
        per_h = {}
        for h in config["horizons"]:
            y = fn(df, h)
            p = [block_permutation_pvalue(f.compute(df), y, f.kind, config["block"],
                                          config["permutation_n"],
                                          f.seed if f.seed is not None else 0)
                 for f in features]
            per_h[h] = dict(zip([f.name for f in features],
                                benjamini_hochberg(p, config["alpha"]), strict=True))
        fdr = {f.name: {h: per_h[h][f.name] for h in config["horizons"]}
               for f in features}
    with _target_swapped(fn):
        return [check_feature(f, df, "full", config, reference=reference,
                              fdr_passed_by_horizon=fdr[f.name]) for f in features]


def fold_capacity(n: int, config: dict) -> dict:
    """How many folds of feature_lab's split can score each horizon.

    fold_ics keeps a fold only if, after trimming ``embargo`` rows at each end
    and taking every h-th row (non-overlapping outcomes), 30 rows remain. So a
    horizon needs n >= folds * (30*h + 2*embargo) rows. Below that,
    check_feature reports "IC sign not consistent across folds (0.00)", a FAIL
    that really means "not assessable with this much history".
    """
    k, e = config["folds"], config["embargo"]
    out = {}
    for h in config["horizons"]:
        per = n // k
        usable = (per - 2 * e if per > 2 * e else per) // h
        out[h] = {"rows_per_fold_after_thinning": int(usable),
                  "assessable": bool(usable >= 30),
                  "min_rows_needed": int(k * (30 * h + 2 * e))}
    return out


def report_rows(reports) -> pd.DataFrame:
    """One row per (feature, horizon). ``assessable`` is False where no fold
    could be scored: read that FAIL as "not enough data", not as absence."""
    rows = []
    for r in reports:
        for h, ph in r.per_horizon.items():
            rows.append({"feature": r.name, "h": h, "ic": ph["ic_mean"],
                         "p": ph["pvalue"], "folds": len(ph["fold_ics"]),
                         "verdict": ph["verdict"], "reasons": "; ".join(ph["reasons"]),
                         "assessable": len(ph["fold_ics"]) > 0,
                         "leak_ok": r.leakage.passed, "overall": r.verdict.level})
    return pd.DataFrame(rows)


# ---------------------------------------------------------------------------
# 4. "finds an effect that is there": planted drivers and a power curve
# ---------------------------------------------------------------------------


def plant_effect(df: pd.DataFrame, driver: pd.Series, strength: float, h: int = 1,
                 seed: int = 0) -> pd.DataFrame:
    """Copy of ``df`` whose value h periods ahead is multiplied by
    exp(strength * z(driver_t) * sd(log growth)): a known causal effect of
    size ``strength`` (in units of the series' own h-period volatility).
    With strength 0 the copy is the original series."""
    out = df.copy()
    c = np.log(out["close"].astype(float).to_numpy())
    g = np.diff(c, n=1)
    sd = float(np.nanstd(c[h:] - c[:-h])) if len(c) > h else float(np.nanstd(g))
    z = driver.astype(float).to_numpy()
    z = (z - np.nanmean(z)) / (np.nanstd(z) or 1.0)
    bump = np.zeros_like(c)
    bump[h:] = strength * sd * np.nan_to_num(z[:-h])
    v = np.exp(c + bump)
    for col in ("open", "high", "low", "close"):
        out[col] = v
    return out


def power_curve(df: pd.DataFrame, strengths=(0.0, 0.05, 0.1, 0.2, 0.3),
                seeds=range(10), h: int = 1, config: dict | None = None,
                outcome: str = "log_growth") -> pd.DataFrame:
    """Detection rate of a planted driver by effect size, with the verdict
    rule as shipped. The driver is fresh noise per seed, so strength 0 is the
    false-positive rate. Answers: with THIS much history, how big must an
    effect be before the check can see it?"""
    cfg = dict(config or general_config(horizons=(h,)))
    cfg["horizons"] = [h]
    rows = []
    for s in strengths:
        for seed in seeds:
            rng = np.random.default_rng(10_000 + seed)
            drv = pd.Series(rng.standard_normal(len(df)), index=df.index)
            d2 = plant_effect(df, drv, s, h=h)
            d2["_driver"] = drv.to_numpy()
            f = column_feature("_driver")
            rep = check_series([f], d2, cfg, outcome=outcome)[0]
            ph = rep.per_horizon[h]
            rows.append({"strength": s, "seed": seed, "ic": ph["ic_mean"],
                         "p": ph["pvalue"], "verdict": ph["verdict"],
                         "detected": ph["verdict"] in ("PASS", "WARN")})
    r = pd.DataFrame(rows)
    return (r.groupby("strength")
             .agg(detection=("detected", "mean"), mean_ic=("ic", "mean"),
                  n=("detected", "size")).reset_index())


# ---------------------------------------------------------------------------
# 5. deal_lab's audit on decisions: "is there enough data to decide?"
# ---------------------------------------------------------------------------


def decision_record(df: pd.DataFrame, act: pd.Series, horizon: int,
                    value_per_unit: float = 1.0, cost: float = 0.0,
                    outcome: str | Callable = "change",
                    side: pd.Series | float = 1.0) -> pd.DataFrame:
    """One row per decision taken by a rule, the way a trade list is one row
    per trade.

    ``act``     boolean Series: the rule says "act" at the end of row t
                (stock up, add staff, run the promotion, open the terrace).
    ``horizon`` periods until the outcome is judged; decisions closer than
                ``horizon`` to the previous one are skipped, so outcomes do
                not overlap (the trade rule "one position at a time").
    payoff    = side * outcome(t, t+h) * value_per_unit - cost
                i.e. extra demand captured, in money, minus the cost of acting.
    """
    fn = OUTCOMES[outcome] if isinstance(outcome, str) else outcome
    y = fn(df, horizon).to_numpy()
    a = act.fillna(False).to_numpy(bool)
    sd = side.to_numpy(float) if isinstance(side, pd.Series) else np.full(len(df), float(side))
    rows, last = [], -10**9
    for t in np.flatnonzero(a):
        if t - last < horizon or not np.isfinite(y[t]):
            continue
        rows.append({"ts": df["ts"].iloc[t], "outcome": float(y[t]),
                     "payoff": float(sd[t] * y[t] * value_per_unit - cost)})
        last = t
    return pd.DataFrame(rows, columns=["ts", "outcome", "payoff"])


def audit_decisions(record: pd.DataFrame, col: str = "payoff") -> dict:
    """deal_lab's ``deal-lab audit`` on a decision record, unchanged.

    The verdict is one of POSITIVE / NEGATIVE / AMBIGUOUS / NOT DISTINGUISHABLE
    FROM ZERO / INSUFFICIENT. ``power.trades_needed_for_observed`` reads, for
    a business, as "decisions needed before an effect this size is visible".
    """
    pnl = record[col].to_numpy(float)
    ci, pw = _audit.widest(pnl), _audit.power(pnl)
    conc, be = _audit.concentration(pnl), _audit.breakeven(pnl)
    return {"n": int(len(pnl)), "mean": float(pnl.mean()) if len(pnl) else None,
            "ci": ci.get("gating"), "power": pw, "concentration": conc,
            "breakeven": be, "verdict": _audit.verdict(pw, ci, conc)}


# ---------------------------------------------------------------------------
# 6. deal_lab's Study on a generic series
# ---------------------------------------------------------------------------


def series_dataset(fine: pd.DataFrame, ts: str, value: str, entry_rule: str,
                   symbol: str, tz: str = "UTC") -> Dataset:
    """A fine, strictly positive series -> deal_lab Dataset.

    path  = the fine series itself (o=h=l=c=value per fine period)
    entry = its ``entry_rule`` aggregates (e.g. hourly -> "1D"):
            open first, high max, low min, close last.
    The barrier question then reads: starting from the end of period t, does
    the series rise by k typical ranges (ATR) before it falls by k, within H
    periods? A first-passage question about any level, not about price.
    Positivity is required: the sign-flip null mirrors moves in log space.
    """
    p = series_frame(fine, ts, value, symbol, tz, keep=[])
    if (p["close"] <= 0).any():
        raise ValueError("series_dataset needs a strictly positive series "
                         "(the sign-flip null works on log moves); shift or "
                         "aggregate it first")
    path = p[["ts", "open", "high", "low", "close", "volume"]].copy()
    path["volume"] = 1.0
    e = (path.set_index("ts")
         .resample(entry_rule, label="left", closed="left")
         .agg({"open": "first", "high": "max", "low": "min", "close": "last",
               "volume": "sum"})
         .dropna(subset=["open"]).reset_index())
    return Dataset(entry=e, path=path, symbol=symbol)


def study_min_research_bars(train: int = 6000, test: int = 1500,
                            purge: int = 48, embargo: int = 48) -> int:
    """Research-slice entry bars a Study needs for ONE walk-forward fold.

    deal_lab.validation.walk_forward with its default purge = embargo = 48;
    run_cell additionally needs >= 300 usable training rows and >= 100 test
    rows, so ``train`` below ~350 cannot work at all. Fewer bars than this
    gives NO_FOLDS on every cell.
    """
    return int(max(train, 300 + purge) + purge + embargo + max(test, 100))


# ---------------------------------------------------------------------------
# 7. helpers fixed by PREREG_2026-11-30.md (written before its data)
# ---------------------------------------------------------------------------


def outcome_vs_trailing(df, h, window: int = 28):
    """log y[t+h] - log mean(y[t-window+1..t]): "busier than the last
    ``window`` periods". Needs y > 0."""
    c = df["close"].astype(float)
    base = c.rolling(window, min_periods=window).mean()
    return _named((np.log(c.shift(-h)) - np.log(base)).to_numpy(), df,
                  f"vs_trail{window}_{h}")


def outcome_excess_trailing(df, h, window: int = 28):
    """y[t+h] - mean(y[t-window+1..t]), in units of the series."""
    c = df["close"].astype(float)
    base = c.rolling(window, min_periods=window).mean()
    return _named((c.shift(-h) - base).to_numpy(), df, f"excess{window}_{h}")


def trailing(kind: str, window: int) -> Callable[[pd.DataFrame, int], pd.Series]:
    """Outcome with a given window: trailing("vs", 24) or trailing("excess", 28)."""
    fn = {"vs": outcome_vs_trailing, "excess": outcome_excess_trailing}[kind]
    return lambda df, h: fn(df, h, window)


OUTCOMES["vs_trailing"] = outcome_vs_trailing
OUTCOMES["excess_trailing"] = outcome_excess_trailing


def anomaly_feature(col: str, window: int, log: bool = False, name: str | None = None) -> Feature:
    """x_t - mean(x_{t-window+1..t}) (or the log version): past rows only."""
    def compute(df):
        x = df[col].astype(float)
        if log:
            x = np.log(x)
        return x - x.rolling(window, min_periods=window).mean()
    return make_feature(name or f"{col}_anom{window}", compute, "continuous", window - 1)


def momentum_feature(col: str, lag: int, name: str | None = None) -> Feature:
    """log x_t - log x_{t-lag}."""
    def compute(df):
        x = np.log(df[col].astype(float))
        return x - x.shift(lag)
    return make_feature(name or f"{col}_mom{lag}", compute, "continuous", lag)


def noise_features(n_iid: int = 10, n_ar: int = 10, phi: float = 0.9,
                   seed0: int = 1000) -> list[Feature]:
    """Pure-noise controls: n_iid N(0,1) then n_ar stationary AR(1) series,
    seeds seed0, seed0+1, ... Independent of the data except for its length."""
    feats = []
    for i in range(n_iid + n_ar):
        seed, ar = seed0 + i, i >= n_iid

        def compute(df, seed=seed, ar=ar):
            e = np.random.default_rng(seed).standard_normal(len(df))
            if ar:
                x = np.empty_like(e)
                x[0] = e[0] / np.sqrt(1 - phi ** 2)
                for t in range(1, len(e)):
                    x[t] = phi * x[t - 1] + e[t]
                e = x
            return pd.Series(e, index=df.index)
        feats.append(make_feature(f"noise_{i:02d}", compute, "continuous", 0, seed))
    return feats


def leak_controls(col: str, window: int = 7) -> list[Feature]:
    """L1: next value of the series (reads row t+1). L2: centred rolling mean
    of ``col`` (reads rows up to t+window//2). Both must fail the proof."""
    l1 = make_feature("L1_next_value", lambda d: d["close"].astype(float).shift(-1))
    l2 = make_feature(f"L2_centred_{col}",
                      lambda d: d[col].astype(float).rolling(window, center=True,
                                                             min_periods=window).mean())
    return [l1, l2]


def column_leak(df: pd.DataFrame, outcome: Callable, h: int = 1,
                name: str = "L3_outcome_column") -> tuple[pd.DataFrame, Feature]:
    """L3: the outcome pre-computed and STORED as a column, then read at row t.
    The leakage proof checks rows, not when a column became known, so this is
    expected to pass it: the documented limit of the proof."""
    out = df.copy()
    out[name] = outcome(df, h).to_numpy()
    return out, column_feature(name)


def head_frame(df: pd.DataFrame, n: int) -> pd.DataFrame:
    """The first n rows, index reset (small-sample arms)."""
    return df.iloc[:n].reset_index(drop=True)


def effective_directions(R: pd.DataFrame) -> dict:
    """Participation ratio of the correlation eigenvalues of the columns of R
    (rows with any NaN dropped): the formula of Study.correlation_structure,
    for series that cannot form a deal_lab Dataset (zeros, weekly sums)."""
    R = R.dropna()
    if R.shape[1] < 2:
        return {"effective_directions": float(R.shape[1]), "n": int(R.shape[1])}
    if len(R) < 10:
        return {"effective_directions": 1.0, "n": int(R.shape[1]),
                "note": f"only {len(R)} overlapping rows"}
    C = R.corr().to_numpy()
    ev = np.linalg.eigvalsh(C)[::-1]
    ev = ev[ev > 0]
    off = C[~np.eye(len(C), dtype=bool)]
    return {"mean_pairwise": float(off.mean()),
            "pc1_share_pct": float(100 * ev[0] / ev.sum()),
            "effective_directions": float((ev.sum() ** 2) / (ev ** 2).sum()),
            "n": int(len(C)), "overlapping_bars": int(len(R))}


def placebos(record: pd.DataFrame, eligible_payoffs: np.ndarray | None = None,
             n: int = 200, seed_days: int = 2000, seed_sign: int = 3000) -> dict:
    """Placebos for a decision record.

    random sign  the rule's own payoffs times random +-1 (seeds seed_sign..):
                 fraction of draws the audit calls POSITIVE or NEGATIVE.
    random days  (if ``eligible_payoffs`` given: the payoff of acting on every
                 eligible decision point, in time order) the same number of
                 decisions on random points (seeds seed_days..), and the rule's
                 mean as a percentile of the placebo means.
    """
    pnl = record["payoff"].to_numpy(float)
    calls = 0
    for i in range(n):
        s = np.random.default_rng(seed_sign + i).choice([-1.0, 1.0], len(pnl))
        r = audit_decisions(pd.DataFrame({"payoff": pnl * s}))["verdict"]
        calls += r.startswith(("POSITIVE", "NEGATIVE"))
    out = {"sign_flip_called_frac": calls / n, "n_draws": n}
    if eligible_payoffs is not None and len(eligible_payoffs) >= len(pnl) > 0:
        e = np.asarray(eligible_payoffs, float)
        means = np.array([np.random.default_rng(seed_days + i)
                          .choice(e, len(pnl), replace=False).mean() for i in range(n)])
        out.update(random_day_mean_median=float(np.median(means)),
                   rule_percentile=float(100 * (means < pnl.mean()).mean()))
    return out


def eligible_payoffs(df: pd.DataFrame, horizon: int, value_per_unit: float,
                     cost: float, outcome) -> np.ndarray:
    """Payoff of acting at every row where the outcome exists (random-day pool)."""
    fn = OUTCOMES[outcome] if isinstance(outcome, str) else outcome
    y = fn(df, horizon).to_numpy()
    y = y[np.isfinite(y)]
    return y * value_per_unit - cost


# ---- dataset loaders (cleaning rules of the prereg) ------------------------


def load_bike(day_csv) -> pd.DataFrame:
    """UCI Bike Sharing day.csv -> series frame (value = cnt) with weather
    columns and a calendar flag for tomorrow, computed from the date only."""
    day = pd.read_csv(day_csv)
    df = series_frame(day, "dteday", "cnt", symbol="BIKE_DC",
                      keep=["temp", "hum", "windspeed", "weathersit"])
    df["tomorrow_weekend"] = ((df["ts"] + pd.Timedelta(days=1)).dt.day_of_week >= 5).astype(float)
    return df


_PRODUCT = r"^\d{5}[A-Z]*$"


def clean_retail(raw_sheets: list[pd.DataFrame]) -> tuple[pd.DataFrame, dict]:
    """Prereg §2.1 cleaning. ``raw_sheets`` in file order; columns Invoice,
    StockCode, Description, Quantity, InvoiceDate, Price, Customer ID, Country."""
    log = {}
    s = [x.copy() for x in raw_sheets]
    for x in s:
        x["InvoiceDate"] = pd.to_datetime(x["InvoiceDate"])
    if len(s) > 1:
        cut = s[1]["InvoiceDate"].min()
        log["overlap_rows_dropped"] = int((s[0]["InvoiceDate"] >= cut).sum())
        s[0] = s[0][s[0]["InvoiceDate"] < cut]
    d = pd.concat(s, ignore_index=True)
    log["rows_raw"] = int(len(d))
    inv = d["Invoice"].astype(str)
    m = inv.str.upper().str.startswith("C")
    log["cancellation_rows"] = int(m.sum()); d = d[~m]
    m = (d["Quantity"] <= 0) | (d["Price"] <= 0)
    log["nonpositive_rows"] = int(m.sum()); d = d[~m]
    code = d["StockCode"].astype(str).str.strip().str.upper()
    m = ~code.str.match(_PRODUCT)
    log["nonproduct_rows"] = int(m.sum())
    d = d[~m].assign(StockCode=code[~m])
    d = d.assign(revenue=d["Quantity"].astype(float) * d["Price"].astype(float),
                 date=d["InvoiceDate"].dt.normalize())
    log["rows_kept"] = int(len(d))
    return d.reset_index(drop=True), log


def load_retail(xlsx) -> tuple[pd.DataFrame, dict]:
    """online_retail_II.xlsx (both sheets; needs openpyxl) -> clean lines."""
    sheets = pd.read_excel(xlsx, sheet_name=None, dtype={"Invoice": str, "StockCode": str})
    return clean_retail(list(sheets.values()))


def retail_daily(lines: pd.DataFrame) -> pd.DataFrame:
    """Trading-day frame: value = revenue; feature columns of prereg §2.4."""
    g = lines.groupby("date")
    day = pd.DataFrame({
        "revenue": g["revenue"].sum(),
        "n_customers_raw": g["Customer ID"].nunique(),
        "n_products_raw": g["StockCode"].nunique(),
        "invoices": g["Invoice"].nunique(),
        "uk_rev": lines[lines["Country"] == "United Kingdom"].groupby("date")["revenue"].sum(),
    }).fillna({"uk_rev": 0.0})
    cust = lines.dropna(subset=["Customer ID"])
    first = cust.groupby("Customer ID")["date"].min()
    per_day = cust.drop_duplicates(["date", "Customer ID"])
    per_day = per_day.assign(new=per_day["Customer ID"].map(first) == per_day["date"])
    day["new_customer_share"] = per_day.groupby("date")["new"].mean()
    day = day.reset_index()
    df = series_frame(day, "date", "revenue", symbol="RETAIL_UK", keep=[])
    df["n_customers"] = np.log1p(day["n_customers_raw"].to_numpy(float))
    df["n_products"] = np.log(day["n_products_raw"].to_numpy(float))
    df["mean_basket"] = np.log(day["revenue"].to_numpy(float) / day["invoices"].to_numpy(float))
    df["uk_share"] = (day["uk_rev"] / day["revenue"]).to_numpy(float)
    df["new_customer_share"] = day["new_customer_share"].to_numpy(float)
    d = df["ts"].dt.tz_localize(None)
    xmas = pd.to_datetime(d.dt.year.astype(str) + "-12-25")
    xmas = xmas.where(xmas >= d, pd.to_datetime((d.dt.year + 1).astype(str) + "-12-25"))
    df["days_to_xmas"] = (xmas - d).dt.days.astype(float)
    df["weekday"] = d.dt.day_of_week.astype(float)
    return df


def launch_record(lines: pd.DataFrame, start="2010-12-01", end="2011-06-09",
                  follow_days: int = 180, margin: float = 0.30,
                  cost: float = 150.0) -> pd.DataFrame:
    """Prereg §2.5: one row per product launch, payoff = margin * revenue in
    the first ``follow_days`` days - cost, ordered by first-sale date."""
    first = lines.groupby("StockCode")["date"].min()
    first = first[(first >= pd.Timestamp(start)) & (first <= pd.Timestamp(end))]
    l = lines[lines["StockCode"].isin(first.index)]
    l = l.assign(first=l["StockCode"].map(first))
    l = l[l["date"] < l["first"] + pd.Timedelta(days=follow_days)]
    rev = l.groupby("StockCode")["revenue"].sum().reindex(first.index, fill_value=0.0)
    rec = pd.DataFrame({"ts": first, "outcome": rev,
                        "payoff": margin * rev - cost}).sort_values("ts")
    return rec.reset_index(names="StockCode")


def weekly_panel(lines: pd.DataFrame, by: str, top: int) -> pd.DataFrame:
    """Weekly (Monday-start) revenue of the ``top`` values of ``by`` by total
    revenue; partial first and last weeks dropped; log(1+x) weekly changes."""
    keys = lines.groupby(by)["revenue"].sum().nlargest(top).index
    l = lines[lines[by].isin(keys)]
    wk = l["date"].dt.to_period("W-SUN").dt.start_time
    W = l.assign(week=wk).pivot_table(index="week", columns=by, values="revenue",
                                      aggfunc="sum", fill_value=0.0)
    full = pd.date_range(W.index.min(), W.index.max(), freq="W-MON")
    W = W.reindex(full, fill_value=0.0).iloc[1:-1]
    return np.log1p(W).diff().iloc[1:]


def monthly_growth(lines: pd.DataFrame, last_month: str = "2011-11") -> pd.Series:
    """log(M_m / M_{m-1}) over complete months up to ``last_month``."""
    m = lines.groupby(lines["date"].dt.to_period("M"))["revenue"].sum()
    m = m[m.index <= pd.Period(last_month)]
    return np.log(m).diff().dropna()
