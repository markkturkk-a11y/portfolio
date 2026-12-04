"""
xlab.gauntlet — put a portfolio rule through every period and every stress.
Selection uses DESIGN only; VALID culls; HOLDOUT is reported once at the end.
"""
import sys, json
sys.path.insert(0, str(__import__('pathlib').Path(__file__).resolve().parents[1]))
import numpy as np, pandas as pd
from xlab import core, signals, portfolio as pf

PERIODS = dict(DESIGN=core.DESIGN, VALID=core.VALID, HOLDOUT=core.HOLDOUT,
               FULL=("2005-01-01", "2026-12-31"))

def run_rule(universe, tf, name, params, venue="retail", periods=("DESIGN","VALID","HOLDOUT")):
    v = signals.REGISTRY[name]
    out = dict(signal=name, params=json.dumps(params, default=str))
    for pn in periods:
        P = pf.build(universe, PERIODS[pn], v["fn"], params, tf=tf, venue=venue)
        if P is None:
            out[f"sr_{pn}"] = np.nan; continue
        s = pf.summarize_port(P)
        out[f"sr_{pn}"]   = s["sharpe"]
        out[f"ret_{pn}"]  = s["ret_yr"]
        out[f"dd_{pn}"]   = s["maxdd"]
        out[f"hit_{pn}"]  = s["yr_hit"]
        out[f"turn_{pn}"] = s["turn_yr"]
    return out

def gauntlet(universe, tf, candidates, venue="retail", nproc=8):
    from multiprocessing import Pool
    args = [(universe, tf, n, p, venue) for n, p in candidates]
    with Pool(nproc) as pool:
        res = pool.starmap(run_rule, args)
    return pd.DataFrame(res)

if __name__ == "__main__":
    d = pd.read_csv(f"{core.OUT}/port_d1_design.csv")
    # take every trend-ish rule, not just the winners, so we can see the whole shape
    cands = [(r.signal, json.loads(r.params)) for r in d.itertuples()]
    U = core.d1_symbols()
    g = gauntlet(U, "D1", cands)
    g.to_csv(f"{core.OUT}/gauntlet_d1.csv", index=False)
    print(len(g), "rules through the gauntlet")
