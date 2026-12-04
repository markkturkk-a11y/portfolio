"""
The single number that decides every strategy in this project.

    edge_per_turn (bps) = gross_return_per_year / turnover_per_year * 1e4

i.e. how many basis points of gross profit one unit of position turnover buys.
It is scale-invariant (doubling size doubles both) and venue-independent.
A rule is tradeable iff  edge_per_turn > cost_bps_per_side.
The ratio  edge_per_turn / cost_bps  is the "viability multiple".
"""
import sys, json
sys.path.insert(0, str(__import__('pathlib').Path(__file__).resolve().parents[1]))
import numpy as np, pandas as pd
from xlab import core, signals

def scan(symbols, tf, period, venue="retail"):
    rows = []
    for sym in symbols:
        try:
            d = core.slice_period(core.load(sym, tf), period)
        except Exception: continue
        if len(d) < 500: continue
        ann = core.bars_per_year(d.index); yrs = len(d) / ann
        ret = d["close"].pct_change().fillna(0).values
        bps = core.cost_bps(sym, venue)
        for name, v in signals.REGISTRY.items():
            if ("h1" in v["tags"]) and tf not in ("H1", "1h"): continue
            for p in v["grid"]:
                try: raw = np.nan_to_num(np.asarray(v["fn"](d, **p), float))
                except Exception: continue
                if np.all(raw == 0): continue
                pos = core.vol_target(raw, ret, ann, 0.15, 64, 3.0)
                bt = core.backtest(d, pos, bps, ann=ann)
                turn = bt["turnover"].sum() / yrs
                if turn < 0.5: continue
                gross = bt["gross"].sum() / yrs
                ept = gross / turn * 1e4
                rows.append(dict(symbol=sym, tf=tf, signal=name, params=json.dumps(p, default=str),
                                 ept_bps=round(ept, 4), cost_bps=bps,
                                 viability=round(ept / bps, 3),
                                 turn_yr=round(turn, 1),
                                 sr_gross=round(core.sharpe(bt["gross"], ann), 3),
                                 sr_net=round(core.sharpe(bt["net"], ann), 3),
                                 gross_yr=round(gross, 4), years=round(yrs, 1)))
    return pd.DataFrame(rows)

if __name__ == "__main__":
    a = scan(core.h1_symbols(), "H1", core.DESIGN)
    b = scan(core.d1_symbols(), "D1", core.DESIGN)
    df = pd.concat([a, b], ignore_index=True)
    df.to_csv(f"{core.OUT}/edge_per_turn.csv", index=False)
    print("rows", len(df))
