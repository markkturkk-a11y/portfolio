"""End-to-end on synthetic data: no market feed required.

Runs the full sequence twice on four independent synthetic markets (seeds
0-3): once with NO edge, once with a planted one. The verdict rule needs the
effect to replicate across at least three independent directions, so one
synthetic symbol can only ever give UNDERPOWERED; four independent symbols
give about four directions, and the two runs reach different verdicts.
The order is the only one the Study accepts: carve, calibrate, measure,
verdict. Takes about 20 seconds.
"""
from pathlib import Path

from deal_lab import Dataset, Study
from deal_lab.power import synthetic_market

OUT = Path("runs_example")
SEEDS = (0, 1, 2, 3)          # one independent synthetic market per seed

for label, alpha in [("no edge", 0.0), ("planted edge", 0.20)]:
    ds = []
    for seed in SEEDS:
        entry, path = synthetic_market(12000, sub_per_entry=6, alpha=alpha, seed=seed)
        ds.append(Dataset(entry=entry, path=path, symbol=f"SYNTH{seed}_{alpha}"))
    st = Study(ds, workdir=OUT / label.replace(" ", "_"),
               cells=[(1.0, 8), (2.0, 24)], train=4000, test=1000)
    st.carve_holdout(months=6)
    # calibrated on sign-flipped copies of this very data; small for speed
    st.calibrate(n_null=6, effects=(0.0, 0.35), seeds=(0, 1), verbose=False)
    cells = st.phase0(verbose=False)
    ok = cells[cells.status == "OK"]
    print(f"\n=== {label} ===")
    print(ok[["symbol", "k", "H", "dLL", "threshold", "ci_lo", "p", "fdr", "pass"]]
          .to_string(index=False))
    v = st.verdict(cells)
    print(f"effective directions: {v['effective_directions']:.2f}")
    print("verdict:", v["verdict"])
