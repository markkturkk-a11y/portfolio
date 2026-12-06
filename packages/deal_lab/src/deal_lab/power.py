"""Calibrate the instrument before trusting it, in both directions.

Two questions have to be answered before any verdict on real data means
anything, and they are different questions:

  **Does it read zero on nothing?**  Run the pipeline on a market with no
  conditional signal. If dLL comes out positive, the machinery manufactures
  edge and every downstream result is worthless.

  **Does it find an effect that is there?**  Inject a known effect of
  increasing size and see when detection starts. An instrument that always
  reads zero passes the first test perfectly and is useless.

Skipping the second is the common mistake: without it, a FAIL cannot be
distinguished from a blind instrument.

Both calibrations are TARGET- and MARKET-specific. Numbers measured for a
directional target on FX say nothing about an amplitude target on equities,
so re-run this whenever either changes.

Where the markets come from matters as much as how many there are. Given a
real dataset, a DIRECTIONAL target is calibrated on that data itself
(``signflip_market``): each entry bar, with its path bars, is mirrored on the
toss of a coin. Calendar, gaps, sessions, volatility clustering and bar shapes
stay exactly as they were; only the direction of the next bar becomes
unpredictable, which is precisely the null. A geometric random walk with a 24h
calendar (the only option in 1.0) has none of that structure, so its null
threshold said little about the real data's false-positive rate.

One trap, learned the hard way and encoded here: for an AMPLITUDE target,
"iid random volatility" is NOT a null. Barriers are ``k * ATR_t`` with ATR a
TRAILING estimate, while resolution depends on volatility going FORWARD, so a
high ATR only means the barrier was placed absolutely wider -- which genuinely
predicts non-resolution. The only true amplitude null is CONSTANT volatility,
so the amplitude target is calibrated on a constant-volatility synthetic market
laid out on the real data's calendar. Sign-flipping keeps the real volatility
dynamics and is therefore NOT an amplitude null.
"""
from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass, field

import numpy as np
import pandas as pd
from scipy import stats

from . import labeller as L
from . import phase0 as P

DIRECTIONAL = ("direction", "none_direction")

EULER = 0.5772156649


# ---------------------------------------------------------------------------
# synthetic markets
# ---------------------------------------------------------------------------

def synthetic_market(n_entry: int, sub_per_entry: int = 6, *,
                     alpha: float = 0.0, vol_rho: float | None = None,
                     constant_vol: bool = False, sigma: float = 0.0012,
                     session_hours: int = 24, seed: int = 0,
                     start: str = "2015-01-02", stamps=None,
                     bar_seconds: int = 3600):
    """A geometric random walk with an optional injected effect.

    ``alpha``      strength of a mean-reversion drift on the previous bar's
                   close location. Drives the DIRECTIONAL target.
    ``vol_rho``    AR(1) persistence of log-volatility. Drives the AMPLITUDE
                   target. ``constant_vol=True`` is the true amplitude null.
    ``session_hours``  bars per day; use 24 for a 24/7 market, or fewer to
                   mimic an exchange session with overnight gaps.
    ``stamps``     entry bar open times to use instead of a generated calendar
                   (e.g. a real dataset's), with bars ``bar_seconds`` long.

    The walk is GEOMETRIC on purpose. An arithmetic walk drifts by
    ``sigma * sqrt(n)`` and, at realistic bar counts, crosses zero -- which
    silently degenerates every price-ratio feature.
    """
    rng = np.random.default_rng(seed)
    if stamps is not None:
        stamps = pd.DatetimeIndex(pd.to_datetime(stamps, utc=True))
        n_entry = min(n_entry, len(stamps))
    n_sub = n_entry * sub_per_entry

    # volatility path
    if constant_vol or vol_rho is None:
        vol = np.ones(n_entry)
    else:
        lv = np.zeros(n_entry)
        eps = rng.normal(0, 0.5, n_entry)
        for b in range(1, n_entry):
            lv[b] = vol_rho * lv[b - 1] + math.sqrt(max(1 - vol_rho ** 2, 1e-9)) * eps[b]
        vol = np.exp(lv)

    # price path with the directional injection
    logp = np.empty(n_sub)
    lp, cl_prev, idx = math.log(100.0), 0.5, 0
    for b in range(n_entry):
        s = sigma * vol[b]
        drift = -alpha * s * (cl_prev - 0.5) * 2.0
        blk = lp + np.cumsum(rng.normal(drift, s, sub_per_entry))
        logp[idx:idx + sub_per_entry] = blk
        idx += sub_per_entry
        lp = blk[-1]
        hi, lo = blk.max(), blk.min()
        cl_prev = 0.5 if hi <= lo else float((blk[-1] - lo) / (hi - lo))
    price = np.exp(logp)

    if stamps is not None:
        ets = stamps[:n_entry]
        step = pd.Timedelta(seconds=bar_seconds) / sub_per_entry
    else:
        # calendar: session_hours bars per weekday, real overnight/weekend gaps
        gen, day, h = [], pd.Timestamp(start, tz="UTC"), 0
        while len(gen) < n_entry:
            if day.day_of_week < 5 or session_hours >= 24:
                gen.append(day + pd.Timedelta(hours=h))
                h += 1
                if h >= session_hours:
                    h = 0
                    day += pd.Timedelta(days=1)
            else:
                day += pd.Timedelta(days=1)
                h = 0
        ets = pd.DatetimeIndex(gen[:n_entry])
        step = pd.Timedelta(hours=1) / sub_per_entry
    pts = [t + step * j for t in ets for j in range(sub_per_entry)]

    wig = price * np.abs(rng.normal(0, 0.0004, n_sub))
    path = pd.DataFrame({"ts": pts, "open": price, "close": price,
                         "high": price + wig, "low": price - wig,
                         "volume": rng.uniform(50, 150, n_sub) * np.repeat(vol, sub_per_entry)})
    rows = []
    for b in range(n_entry):
        blk = path.iloc[b * sub_per_entry:(b + 1) * sub_per_entry]
        rows.append({"ts": ets[b], "open": blk["open"].iloc[0],
                     "high": blk["high"].max(), "low": blk["low"].min(),
                     "close": blk["close"].iloc[-1], "volume": blk["volume"].sum()})
    return pd.DataFrame(rows), path


def signflip_market(entry: pd.DataFrame, path: pd.DataFrame, *,
                    effect: float = 0.0, seed: int = 0,
                    bar_seconds: int | None = None):
    """A null (``effect=0``) or a planted effect, built from REAL bars.

    Every entry bar keeps its own path bars -- their sizes, intra-bar shapes,
    gaps, calendar and volume -- but is mirrored (each log move negated, high
    and low swapped) on the toss of a coin. Path bars outside every entry bar
    get coins of their own. With fair coins the future is a mirror-symmetric
    copy of itself whatever happened before, so P(up first) is exactly 1/2
    given anything a feature can see: a null with the real data's structure.

    ``effect`` in [0, 1] plants mean reversion. The coin of bar t picks the
    direction of its body (open to close): "up" with probability
    ``0.5 - effect * (close_location_{t-1} - 0.5)``, so a bar that closed at
    its high is followed by a falling bar with probability ``0.5 + effect / 2``;
    the bar is mirrored when that direction differs from its original one.
    With ``effect=0`` the mirroring coin is fair and independent of everything,
    which is the null above. The entry frame is re-aggregated from the new
    path, so the two stay consistent by construction.
    """
    if not 0.0 <= effect <= 1.0:
        raise ValueError("effect must be in [0, 1]")
    rng = np.random.default_rng(seed)
    e_ts = L._seconds(entry["ts"])
    bs = bar_seconds or L.infer_bar_seconds(e_ts)
    e_cl = L.bar_close_times(e_ts, bs)
    p_ts = L._seconds(path["ts"])
    o, h, lo, c = (np.log(path[k].to_numpy(np.float64)) for k in ("open", "high", "low", "close"))
    prev_c = np.concatenate([[o[0]], c[:-1]])
    gap, up, dn, body = o - prev_c, h - o, lo - o, c - o

    # path bars of each entry bar: [start_t, end_t)
    start = np.searchsorted(p_ts, e_ts, side="left")
    end = np.searchsorted(p_ts, e_cl, side="left")
    has = end > start
    owner = np.full(len(p_ts), -1, dtype=np.int64)
    for t in np.nonzero(has)[0]:
        owner[start[t]:end[t]] = t

    # close location and body direction of each entry bar, in log space,
    # before any flip
    cl0 = np.full(len(e_ts), 0.5)
    dir0 = np.ones(len(e_ts))
    ref = np.concatenate([[0.0], np.cumsum(gap + body)])     # close of path bar i = ref[i+1]
    for t in np.nonzero(has)[0]:
        a, b = start[t], end[t]
        hi = np.max(ref[a:b] + gap[a:b] + up[a:b])
        lw = np.min(ref[a:b] + gap[a:b] + dn[a:b])
        if hi > lw:
            cl0[t] = (ref[b] - lw) / (hi - lw)
        dir0[t] = 1.0 if ref[b] >= ref[a] + gap[a] else -1.0

    u = rng.random(len(e_ts))
    signs = np.empty(len(e_ts))
    prev_cl = 0.5
    for t in range(len(e_ts)):
        want_up = u[t] < 0.5 - effect * (prev_cl - 0.5)
        s_ = dir0[t] if want_up else -dir0[t]               # mirror iff it must turn
        signs[t] = s_
        if has[t]:
            prev_cl = cl0[t] if s_ > 0 else 1.0 - cl0[t]
    own = np.where(rng.random(len(p_ts)) < 0.5, 1.0, -1.0)
    s = np.where(owner >= 0, signs[np.maximum(owner, 0)], own)

    closes = o[0] + np.cumsum(s * (gap + body))
    new_o = np.concatenate([[o[0]], closes[:-1]]) + s * gap
    new_c = new_o + s * body
    # clamp: the open/close and high/low are built along different float paths
    new_h = np.maximum(new_o + np.where(s > 0, up, -dn), np.maximum(new_o, new_c))
    new_l = np.minimum(new_o + np.where(s > 0, dn, -up), np.minimum(new_o, new_c))
    vol = (path["volume"].to_numpy(np.float64) if "volume" in path
           else np.ones(len(p_ts)))
    P_ = pd.DataFrame({"ts": pd.to_datetime(p_ts, unit="s", utc=True),
                       "open": np.exp(new_o), "high": np.exp(new_h),
                       "low": np.exp(new_l), "close": np.exp(new_c),
                       "volume": vol})

    # entry bars re-aggregated over exactly their own path bars
    t_ok = np.nonzero(has)[0]
    idx = np.empty(2 * len(t_ok), dtype=np.int64)
    idx[0::2], idx[1::2] = start[t_ok], end[t_ok]

    def pad(x):                                              # reduceat needs every idx < len
        return np.append(x, x[-1])

    hi_ = np.maximum.reduceat(pad(P_["high"].to_numpy()), idx)[0::2]
    lo_ = np.minimum.reduceat(pad(P_["low"].to_numpy()), idx)[0::2]
    vs_ = np.add.reduceat(pad(vol), idx)[0::2]
    E_ = pd.DataFrame({"ts": pd.to_datetime(e_ts[t_ok], unit="s", utc=True),
                       "open": P_["open"].to_numpy()[start[t_ok]],
                       "high": hi_, "low": lo_,
                       "close": P_["close"].to_numpy()[end[t_ok] - 1],
                       "volume": vs_})
    return E_, P_


# ---------------------------------------------------------------------------
# calibration
# ---------------------------------------------------------------------------

@dataclass
class Calibration:
    """Per-cell empirical thresholds and the power curve behind them."""
    null: pd.DataFrame          # per-cell null distribution summary
    curve: pd.DataFrame         # detection rate by injected effect size
    meta: dict = field(default_factory=dict)   # how and on what it was measured

    def _row(self, k: float, H: int):
        return self.null[(self.null.k == k) & (self.null.H == H)]

    def threshold(self, k: float, H: int) -> float:
        r = self._row(k, H)
        return float(r["null_p95"].iloc[0]) if len(r) else float("nan")

    def eligible(self, k: float, H: int) -> bool:
        r = self._row(k, H)
        return bool(r["eligible"].iloc[0]) if len(r) else False

    def min_detectable(self, k: float, H: int, power: float = 0.8):
        c = self.curve[(self.curve.k == k) & (self.curve.H == H)]
        ok = c[c["detection"] >= power]
        return float(ok["effect"].min()) if len(ok) else None


def _q95(x) -> float:
    return float(np.quantile(np.asarray(x, dtype=float), 0.95))


def _frac_below_05(x) -> float:
    return float((np.asarray(x, dtype=float) < 0.05).mean())


def calibrate(cells, feature_fn, *, target: str = "direction",
              source=None, n_entry: int | None = None, sub_per_entry: int = 6,
              effects=None, seeds=(0, 1, 2), n_null: int = 20,
              train: int = 4000, test: int = 1000, session_hours: int = 24,
              max_nominal_fpr: float = 0.25, alpha_fdr: float = 0.05,
              verbose: bool = True) -> Calibration:
    """Measure the null and the power curve for a set of geometry cells.

    ``feature_fn(entry_df) -> np.ndarray`` supplies the same features the real
    study will use -- calibrating a different feature set proves nothing.

    ``source`` is a ``Dataset`` (normally the research slice of the data being
    studied). With it, directional targets are calibrated on sign-flipped copies
    of that data and the amplitude target on a constant-volatility market with
    its calendar. Without it, on a synthetic 1h market with ``session_hours``
    bars a day (the 1.0 behaviour). ``n_entry`` caps the number of entry bars
    used (the most recent ones); ``None`` uses all of ``source``, or 20000
    synthetic bars.

    A cell is ELIGIBLE when its nominal test misfires at most
    ``max_nominal_fpr`` of the time on the null and at least half of the null
    runs produced it. Detection on the power curve uses exactly the pass rule
    of a real run (``phase0.cell_pass``), BH included.
    """
    amp = target == "resolve"
    if source is not None:
        e_src, p_src = source.entry, source.path
        if n_entry is not None and len(e_src) > n_entry:
            e_src = e_src.iloc[-n_entry:].reset_index(drop=True)
            p_src = p_src[p_src["ts"] >= e_src["ts"].iloc[0]].reset_index(drop=True)
        bs, sub = source.bar_seconds, source.sub_per_entry
        mode = "synthetic_on_calendar" if amp else "signflip"
    else:
        e_src = p_src = None
        bs, sub = 3600, sub_per_entry
        mode = "synthetic"
    if effects is None:
        effects = ((0.0, 0.1, 0.2, 0.35, 0.5) if mode == "signflip"
                   else (0.0, 0.02, 0.05, 0.10, 0.20))

    def market(effect: float, seed: int, null: bool):
        if mode == "signflip":
            return signflip_market(e_src, p_src, effect=effect, seed=seed,
                                   bar_seconds=bs)
        kw = ({"vol_rho": None if null else effect,
               "constant_vol": null or effect == 0.0} if amp
              else {"alpha": 0.0 if null else effect})
        if mode == "synthetic_on_calendar":
            return synthetic_market(len(e_src), sub, stamps=e_src["ts"],
                                    bar_seconds=bs, seed=seed, **kw)
        return synthetic_market(n_entry or 20000, sub, seed=seed,
                                session_hours=session_hours, **kw)

    def run(e, p, seed):
        tab = L.build_tables(e, p, bar_seconds=bs)
        X = np.asarray(feature_fn(e), dtype=float)
        out = []
        for k, H in cells:
            r = P.run_cell(tab, p, X, k, H, sub, train=train, test=test,
                           seed=seed, boosted=None, target=target)
            if r.get("status") == "OK":
                g = r["ci"]["gating"]
                out.append({"k": k, "H": H, "dLL": r["dLL_mean"], "p": g["p_value"],
                            "lo": g["lo"], "sign": r["sign_consistency"]})
        return out

    # --- null: no signal by construction -------------------------------
    null_rows = []
    for s_ in range(n_null):
        e, p = market(0.0, 1000 + s_, null=True)
        null_rows += run(e, p, s_)
        if verbose:
            print(f"  null {s_ + 1}/{n_null}", flush=True)

    N = pd.DataFrame(null_rows, columns=["k", "H", "dLL", "p", "lo", "sign"])
    null = (N.groupby(["k", "H"])
             .agg(n=("dLL", "size"), null_mean=("dLL", "mean"),
                  null_p95=("dLL", _q95), nominal_fpr=("p", _frac_below_05))
             .reset_index())
    # a cell whose nominal test misfires this often cannot carry a verdict,
    # and a 95th percentile of a handful of runs is not a threshold
    null["eligible"] = ((null["nominal_fpr"] <= max_nominal_fpr)
                        & (null["n"] >= max(5, n_null // 2)))
    cal = Calibration(null=null, curve=pd.DataFrame())

    # --- power: inject an effect of increasing size ---------------------
    curve_rows = []
    for eff in effects:
        for s_ in seeds:
            e, p = market(eff, s_, null=False)
            rows = run(e, p, s_)
            if not rows:
                continue
            fdr = P.fdr_flags([r["k"] for r in rows], [r["p"] for r in rows], alpha_fdr)
            for r, f in zip(rows, fdr, strict=True):
                curve_rows.append({
                    "effect": eff, "seed": s_, "k": r["k"], "H": r["H"],
                    "dLL": r["dLL"],
                    "detected": P.cell_pass(r["dLL"], r["lo"], r["sign"],
                                            cal.threshold(r["k"], r["H"]),
                                            cal.eligible(r["k"], r["H"]), bool(f))})
        if verbose:
            print(f"  effect={eff}", flush=True)

    C = pd.DataFrame(curve_rows, columns=["effect", "seed", "k", "H", "dLL", "detected"])
    cal.curve = (C.groupby(["k", "H", "effect"])
                  .agg(dLL=("dLL", "mean"), detection=("detected", "mean"))
                  .reset_index())
    cal.meta = {"mode": mode, "target": target, "n_null": n_null,
                "effects": list(effects), "seeds": list(seeds),
                "entry_bars": int(len(e_src)) if e_src is not None else int(n_entry or 20000),
                "bar_seconds": int(bs), "sub_per_entry": int(sub),
                "train": train, "test": test,
                "max_nominal_fpr": max_nominal_fpr, "alpha_fdr": alpha_fdr,
                "effect_unit": ("P(next bar mirrors) tilt: up-probability = 0.5 - "
                                "effect*(close_location - 0.5)" if mode == "signflip"
                                else "vol_rho (AR1 log-vol)" if amp
                                else "alpha (mean-reversion drift)")}
    return cal


# ---------------------------------------------------------------------------
# selection bias across many trials
# ---------------------------------------------------------------------------

def expected_max_sharpe(n_trials: int, sd_sharpe: float) -> float:
    """Best Sharpe expected from ``n_trials`` strategies with NO edge.

    Deflated Sharpe (Bailey & Lopez de Prado). Run enough variants and the
    maximum is positive by construction; a winner has to clear this bar first.
    """
    if n_trials < 2 or sd_sharpe <= 0:
        return 0.0
    a = stats.norm.ppf(1.0 - 1.0 / n_trials)
    b = stats.norm.ppf(1.0 - 1.0 / (n_trials * math.e))
    return sd_sharpe * ((1 - EULER) * a + EULER * b)


def effective_trials(fingerprints) -> int:
    """Distinct strategies among a set of runs.

    Runs that differ only in position sizing share entry/exit timing and are
    ONE trial, not several. Use ``trade_fingerprint`` where the trades are at
    hand; a ``(trade_count, win_rate)`` pair is a crude fallback that merges
    different strategies which happen to share both numbers.
    """
    return len(set(fingerprints))


def trade_fingerprint(entry_times, sides=None) -> str:
    """Size-free identity of a trade list: the sequence of entry times (and
    sides). Two runs with the same fingerprint are one trial."""
    t = L._seconds(pd.Series(entry_times))
    order = np.argsort(t, kind="stable")
    h = hashlib.sha256(t[order].tobytes())
    if sides is not None:
        h.update(np.asarray(sides, dtype=np.int8)[order].tobytes())
    return h.hexdigest()[:16]
