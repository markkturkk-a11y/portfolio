"""
xlab.sweep — run every signal x every parameter x every instrument, with cost,
on a given period.  Records enough diagnostics to cull honestly afterwards.
"""
import sys, os, json, itertools, time
sys.path.insert(0, str(__import__('pathlib').Path(__file__).resolve().parents[1]))
import numpy as np, pandas as pd
from multiprocessing import Pool
from xlab import core, signals

def eval_one(df, fn, params, sym, bps, sizing="vt", target=0.15):
    raw = np.nan_to_num(np.asarray(fn(df, **params), float))
    if np.all(raw == 0): return None
    ann = core.bars_per_year(df.index)
    if sizing == "vt":
        pos = core.vol_target(raw, df["close"].pct_change().fillna(0).values, ann,
                              target=target, span=64, cap_lev=3.0)
    else:
        pos = raw
    bt = core.backtest(df, pos, bps, ann=ann)
    s = core.summarize(bt)
    # sub-period stability: yearly net sums
    yr = pd.Series(bt["net"], index=df.index).groupby(df.index.year).sum()
    s.update(symbol=sym, sizing=sizing,
             pos_years=int((yr > 0).sum()), tot_years=int(len(yr)),
             yr_hit=round(float((yr > 0).mean()), 3),
             sr_net=s["sharpe"])
    return s

def job(args):
    sym, tf, period, sizings, venue = args
    try:
        d = core.slice_period(core.load(sym, tf), period)
    except Exception:
        return []
    if len(d) < 500: return []
    bps = core.cost_bps(sym, venue)
    rows = []
    is_h1 = tf in ("H1", "1h", "15m")
    for name, v in signals.REGISTRY.items():
        if ("h1" in v["tags"]) and not is_h1:  continue
        for p in v["grid"]:
            for sz in sizings:
                try:
                    r = eval_one(d, v["fn"], p, sym, bps, sizing=sz)
                except Exception:
                    r = None
                if r is None: continue
                r.update(signal=name, params=json.dumps(p, default=str), tf=tf, venue=venue, bps=bps)
                rows.append(r)
    return rows

def run(universe, period, out, sizings=("vt",), venue="retail", nproc=8):
    t0 = time.time()
    args = [(s, tf, period, sizings, venue) for s, tf in universe]
    with Pool(nproc) as pool:
        res = pool.map(job, args)
    rows = [r for sub in res for r in sub]
    df = pd.DataFrame(rows)
    df.to_csv(out, index=False)
    print(f"{out}: {len(df)} rows, {time.time()-t0:.0f}s")
    return df

if __name__ == "__main__":
    which = sys.argv[1] if len(sys.argv) > 1 else "design"
    H1 = [(s, "H1") for s in core.h1_symbols()]
    D1 = [(s, "D1") for s in core.d1_symbols()]
    CR = [(s, "1h") for s in core.crypto_symbols()]
    if which == "design":
        run(H1 + D1, core.DESIGN, f"{core.OUT}/sweep_design.csv", sizings=("vt", "raw"))
    elif which == "crypto":
        run(CR, ("2018-01-01", "2026-12-31"), f"{core.OUT}/sweep_crypto.csv", sizings=("vt",))
