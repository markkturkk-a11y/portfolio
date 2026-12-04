"""Post-hoc analyses of run1. Written AFTER the single run (2026-10-31), so nothing here is pre-registered:
every number is exploratory, is labelled so in RUN.md, and changes no verdict. Inputs are the frozen run1 outputs
and bench/data; the frozen libraries are reused unchanged.

  P1  H3   95% CI of the true-rate ratio (with / without displacement) for definitions (a) and (b); a_only events
  P2  H8   Chronos-2 rank IC after its release (2025-11-01 ..) and before, stationary-bootstrap CI
  P3  H4   M1b (short-term reversal) rank IC against the close-to-close target, the overnight gap it cannot trade,
           and the tradable open-to-open return
  P4  H1   permutation floor of feature_lab p-values (1 / (n_perm + 1)) against the asset-wide BH threshold
  P5  H7   I7 (selection on the test period): what the buggy pipeline would report (naive PSR, N = 1) next to
           the pre-registered measure (Deflated Sharpe over the selection family)
  P6  all  H3 / H4 / H6 key numbers on test dates before 2020 only: no overlap with the US500 CFD data used during
           development (found after the run, DEVIATIONS R9)

    python bench/post/posthoc_run1.py          -> bench/results/run1/posthoc/{p1..p5}.csv, posthoc.json
"""
from __future__ import annotations

import math
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
for p in (ROOT, ROOT / "dr"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from bench import run_common as rc  # noqa: E402
from bench.lib import stats, targets  # noqa: E402

RUN = ROOT / "bench" / "results" / "run1"
OUT = RUN / "posthoc"
REPS, BLOCK, SEED = 2000, 20, 0
PRIMARY = [a for a in rc.assets("run1") if a.primary]


def p1_h3() -> pd.DataFrame:
    ev = pd.read_csv(RUN / "run_dr_struct" / "events.csv")
    rng = np.random.default_rng(SEED)
    rows = []
    for (asset, kind), g in ev.groupby(["asset", "kind"]):
        t = g["true"].to_numpy(int)
        for d in ("a", "b"):
            w = g[f"disp_{d}"].to_numpy(int) == 1
            k1, n1, k0, n0 = t[w].sum(), w.sum(), t[~w].sum(), (~w).sum()
            ratio = (k1 / n1) / (k0 / n0) if n1 and k0 else float("inf")
            boot = []
            for _ in range(REPS):
                ix = rng.integers(len(g), size=len(g))
                tw, ww = t[ix], w[ix]
                r1 = tw[ww].mean() if ww.any() else np.nan
                r0 = tw[~ww].mean() if (~ww).any() else np.nan
                boot.append(r1 / r0 if r0 > 0 else np.inf)
            boot = np.asarray(boot, float)
            boot = boot[~np.isnan(boot)]
            lo, hi = np.quantile(boot, [0.025, 0.975])
            rows.append({"asset": asset, "kind": kind, "definition": d, "n_with": n1, "k_with": k1, "n_without": n0,
                         "k_without": k0, "ratio": ratio, "ratio_ci_lo": lo, "ratio_ci_hi": hi,
                         "share_boot_ratio_ge_2": float((boot >= 2).mean()),
                         "p_one_sided": stats.two_prop_test(k1, n1, k0, n0)["p_one_sided"]})
        a_only = (g["disp_a"] == 1) & (g["disp_b"] == 0)
        both = (g["disp_a"] == 1) & (g["disp_b"] == 1)
        rows.append({"asset": asset, "kind": kind, "definition": "a_only", "n_with": int(a_only.sum()),
                     "k_with": int(t[a_only.to_numpy()].sum()), "n_without": int(both.sum()),
                     "k_without": int(t[both.to_numpy()].sum())})
    return pd.DataFrame(rows)


def _ic_ci(pred, target) -> tuple[float, float, float, int]:
    m = np.isfinite(pred) & np.isfinite(target)
    x, y = pred[m], target[m]
    if len(x) < 30:
        return float("nan"), float("nan"), float("nan"), int(len(x))
    lo, hi = stats.bootstrap_ci(stats.spearman, x, y, block=BLOCK, reps=REPS, seed=SEED)
    return stats.spearman(x, y), lo, hi, int(len(x))


def p2_h8() -> pd.DataFrame:
    rows = []
    for a in PRIMARY:
        df = rc.load(a)
        cp = pd.read_parquet(RUN / "run_chronos" / f"preds_{a.name}.parquet")
        cp = cp[cp["task"] == "return"]
        for h in rc.HORIZONS:
            tgt = pd.Series(targets.fwd_logret(df, h).to_numpy(), index=pd.DatetimeIndex(df["date"]))
            s = cp[cp["h"] == h].set_index("date")["pred"].sort_index()
            y = tgt.reindex(s.index).to_numpy(float)
            post = s.index >= rc.CHRONOS_RELEASE
            for period, m in (("pre_release_possibly_contaminated", ~post), ("post_release", post)):
                ic, lo, hi, n = _ic_ci(s.to_numpy(float)[m], y[m])
                rows.append({"asset": a.name, "h": h, "period": period, "n_rows": n, "ic_pooled": ic,
                             "ci_lo": lo, "ci_hi": hi})
    return pd.DataFrame(rows)


def p3_reversal_timing() -> pd.DataFrame:
    rows = []
    for a in PRIMARY:
        df = rc.load(a)
        o, c = df["open"].to_numpy(float), df["close"].to_numpy(float)
        n = len(df)
        pr = pd.read_parquet(RUN / "run_ml" / f"preds_{a.name}.parquet")
        for h in (1, 5):
            sub = pr[(pr["task"] == "return") & (pr["model"] == "M1b") & (pr["h"] == h)]
            i = pd.DatetimeIndex(df["date"]).get_indexer(pd.DatetimeIndex(sub["date"]))
            pred = sub["pred"].to_numpy(float)
            gap = np.full(n, np.nan); gap[:-1] = np.log(o[1:] / c[:-1])                    # close t -> open t+1
            o2o = np.full(n, np.nan); o2o[: n - 1 - h] = np.log(o[1 + h:] / o[1: n - h])  # open t+1 -> open t+1+h
            for name, y in (("close_to_close_target", sub["target"].to_numpy(float)),
                            ("overnight_gap_not_tradable", gap[i]),
                            ("open_to_open_tradable", o2o[i])):
                s = stats.ic_summary(sub["date"], pred, y)
                ic, lo, hi, m = _ic_ci(pred, y)
                rows.append({"asset": a.name, "h": h, "target": name, "n_rows": m, "ic_mean_years": s["ic_mean"],
                             "ic_t": s["ic_t"], "p_one_sided": s["p_one_sided"], "ic_pooled": ic,
                             "ci_lo": lo, "ci_hi": hi})
    return pd.DataFrame(rows)


def p4_perm_floor() -> pd.DataFrame:
    v = pd.read_csv(RUN / "run_feature_lab" / "verdicts.csv")
    n_perm = rc.settings("run1")["fl_permutation_n"]
    floor = 1.0 / (n_perm + 1)
    rows = []
    for asset, g in v.groupby("asset"):
        p = g["p_exact"].to_numpy(float)
        m = int(np.isfinite(p).sum())
        at_floor = int(np.isclose(p, floor).sum())
        k_needed = math.ceil(floor * m / 0.05 - 1e-9)
        rows.append({"asset": asset, "tests_m": m, "p_floor": floor, "tests_at_floor": at_floor,
                     "bh_rank_needed_for_floor": k_needed, "floor_survives_bh": at_floor >= k_needed,
                     "bh_all_rejections": int(g["bh_all"].sum()),
                     "bh_recomputed": int(stats.bh(p).sum())})
    return pd.DataFrame(rows)


def p5_i7() -> pd.DataFrame:
    from bench.run_bugs import run_ml_family
    from bench.bugs.i7_holdout_selection import pick_best_on_test
    rows = []
    for a in PRIMARY:
        df = rc.load(a)
        trade = targets.trade_returns(df, a.trade_mode).to_numpy(float)
        pool, _ = run_ml_family("run1", a, df, trade)
        best = pick_best_on_test(pd.Series({k: v["sharpe"] for k, v in pool.items()}))
        bs = pool[best]
        rows.append({"asset": a.name, "selected": best, "family_n": len(pool), "sharpe_reported": bs["sharpe"],
                     "excess_sharpe": bs["excess_sharpe"],
                     "naive_psr_raw_vs_0": stats.probabilistic_sr(bs["r"], 0.0),
                     "naive_psr_excess_vs_0": stats.probabilistic_sr(bs["ex"], 0.0),
                     "preregistered_dsr_excess": stats.deflated_sr(bs["ex"], [v["ex_period"] for v in pool.values()]),
                     "expected_max_sharpe_under_null": stats.expected_max_sr([v["sr_period"] for v in pool.values()])
                     * math.sqrt(252)})
    return pd.DataFrame(rows)


OVERLAP_START = pd.Timestamp("2020-01-01")   # US500 CFD development data (dr_mine, deal_lab) start 2020-02 (DEVIATIONS R9)


def p6_no_overlap() -> pd.DataFrame:
    """Key numbers on test dates before OVERLAP_START only (no overlap with any US500 development data) vs all dates."""
    rows = []
    ev = pd.read_csv(RUN / "run_dr_struct" / "events.csv", parse_dates=["date"])
    for a in PRIMARY:
        pr = pd.read_parquet(RUN / "run_ml" / f"preds_{a.name}.parquet")
        for window, keep in (("all", lambda d: d == d), ("before_2020", lambda d: d < OVERLAP_START)):
            for task, model, h in (("vol", "V0", 5), ("vol", "V0", 20), ("return", "M1b", 1), ("return", "M1b", 5),
                                   ("return", "M1b", 20)):
                sub = pr[(pr["task"] == task) & (pr["model"] == model) & (pr["h"] == h)]
                sub = sub[keep(sub["date"])]
                s = stats.ic_summary(sub["date"], sub["pred"], sub["target"])
                rows.append({"asset": a.name, "window": window, "item": f"{task}:{model}:h{h}", "n": len(sub),
                             "ic_mean_years": s["ic_mean"], "p_one_sided": s["p_one_sided"], "n_years": s["n_years"]})
            g = ev[(ev["asset"] == a.name) & (ev["kind"] == "flip") & keep(ev["date"])]
            t = g["true"].to_numpy(int)
            for d in ("a", "b"):
                w = g[f"disp_{d}"].to_numpy(int) == 1
                tp = stats.two_prop_test(int(t[w].sum()), int(w.sum()), int(t[~w].sum()), int((~w).sum()))
                rows.append({"asset": a.name, "window": window, "item": f"H3 flip ({d}) ratio", "n": len(g),
                             "ic_mean_years": tp["rate1"] / tp["rate2"] if tp["rate2"] else float("inf"),
                             "p_one_sided": tp["p_one_sided"], "n_years": int(g["year"].nunique())})
    return pd.DataFrame(rows)


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    res = {}
    for name, fn in (("p1_h3_ratio_ci", p1_h3), ("p2_h8_chronos_post_release", p2_h8),
                     ("p3_reversal_timing", p3_reversal_timing), ("p4_permutation_floor", p4_perm_floor),
                     ("p5_i7_naive_vs_deflated", p5_i7), ("p6_before_2020_no_dev_overlap", p6_no_overlap)):
        d = fn()
        d.to_csv(OUT / f"{name}.csv", index=False)
        res[name] = d.to_dict(orient="records")
        print(f"== {name}\n{d.to_string(index=False, float_format=lambda x: f'{x:.4g}')}\n")
    rc.write_json(OUT / "posthoc.json", {"note": "post-hoc, exploratory, written after run1; changes no verdict",
                                        "reps": REPS, "block": BLOCK, "seed": SEED, "results": res})


if __name__ == "__main__":
    main()
