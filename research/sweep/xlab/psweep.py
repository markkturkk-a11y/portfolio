import sys, os, json, time
sys.path.insert(0, str(__import__('pathlib').Path(__file__).resolve().parents[1]))
import numpy as np, pandas as pd
from multiprocessing import Pool
from xlab import core, signals, portfolio as pf

def job(a):
    name, params, universe, tf, period, venue = a
    v = signals.REGISTRY[name]
    try:
        P = pf.build(universe, period, v["fn"], params, tf=tf, venue=venue)
    except Exception as e:
        return None
    if P is None: return None
    s = pf.summarize_port(P)
    s.update(signal=name, params=json.dumps(params, default=str), tf=tf, venue=venue,
             tags="|".join(v["tags"]))
    return s

def run(universe, tf, period, out, venue="retail", nproc=8, only_h1=False):
    jobs = []
    for name, v in signals.REGISTRY.items():
        if ("h1" in v["tags"]) and tf not in ("H1", "1h"): continue
        for p in v["grid"]:
            jobs.append((name, p, universe, tf, period, venue))
    t0 = time.time()
    with Pool(nproc) as pool:
        res = [r for r in pool.map(job, jobs) if r]
    df = pd.DataFrame(res).sort_values("sharpe", ascending=False)
    df.to_csv(out, index=False)
    print(f"{out}: {len(df)}/{len(jobs)} configs, {time.time()-t0:.0f}s")
    return df

if __name__ == "__main__":
    mode = sys.argv[1]
    D1U = [s for s in core.d1_symbols()]
    H1U = core.h1_symbols()
    if mode == "d1":
        run(D1U, "D1", core.DESIGN, f"{core.OUT}/port_d1_design.csv")
    elif mode == "h1":
        run(H1U, "H1", core.DESIGN, f"{core.OUT}/port_h1_design.csv")
