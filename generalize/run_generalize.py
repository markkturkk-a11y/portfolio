"""The pre-registered run (PREREG_2026-11-30.md) on one dataset.

    python generalize/run_generalize.py bike   <data dir> <out dir> [--dry]
    python generalize/run_generalize.py retail <data dir> <out dir> [--dry]

--dry cuts every count (permutations, leak samples, seeds, placebo draws) to
check the plumbing on synthetic data; its numbers are not results.
Every block writes its own file as soon as it is done.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import warnings
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import adapter as A  # noqa: E402

warnings.simplefilter("ignore")
_ap = argparse.ArgumentParser(
    description="Run the pre-registered study (PREREG_2026-11-30.md) on one dataset.",
    epilog="example: python generalize/run_generalize.py bike generalize/data/bike out/bike --dry")
_ap.add_argument("ds", choices=("bike", "retail"), help="which dataset to run")
_ap.add_argument("src", type=Path, help="data directory written by generalize/fetch_data.py "
                 "(e.g. generalize/data/bike)")
_ap.add_argument("out", type=Path, help="output directory (created if missing)")
_ap.add_argument("--dry", action="store_true",
                 help="cut every count to check the plumbing; its numbers are not results")
_ap.add_argument("--resume-r3", action="store_true",
                 help="retail only, after a crash in R3: redo R3 and the power curve only")
_args = _ap.parse_args()
DS, SRC, OUT = _args.ds, _args.src, _args.out
DRY = _args.dry
RESUME = _args.resume_r3   # after a crash in R3: redo R3 and the power curve only
OUT.mkdir(parents=True, exist_ok=True)

PERM, LEAK, LEAK_PC = (19, 30, 20) if DRY else (500, 5000, 200)
SEEDS = range(3) if DRY else range(20)
N_PLACEBO = 5 if DRY else 200
STRENGTHS = (0.0, 0.05, 0.1, 0.2, 0.3, 0.5)
T0 = time.time()


def log(*a):
    print(f"[{DS} {time.time() - T0:7.1f}s]", *a, flush=True)


def dump(name, obj):
    p = OUT / name
    if isinstance(obj, pd.DataFrame):
        obj.to_csv(p, index=False)
    else:
        p.write_text(json.dumps(obj, indent=2, default=lambda x: None if x is None else
                                (float(x) if isinstance(x, (np.floating, np.integer)) else str(x))))
    log("wrote", p.name)


def dev_feature(col, window, name):
    """log x_t - log mean(x_{t-window+1..t}) (prereg definition, rows <= t)."""
    def compute(df):
        x = df[col].astype(float)
        return np.log(x) - np.log(x.rolling(window, min_periods=window).mean())
    return A.make_feature(name, compute, "continuous", window - 1)


def flat_audit(res, label, **extra):
    ci, pw, cc = res["ci"] or {}, res["power"] or {}, res["concentration"] or {}
    row = {"arm": label, "n": res["n"], "mean": res["mean"],
           "ci_lo": ci.get("lo"), "ci_hi": ci.get("hi"), "ci_block": ci.get("block"),
           "mde": pw.get("min_detectable_expectancy"),
           "n_effective": pw.get("n_effective"),
           "decisions_needed_for_observed": pw.get("trades_needed_for_observed"),
           "top1_share_pct": cc.get("top1_share_pct"), "top3_share_pct": cc.get("top3_share_pct"),
           "total": cc.get("total"), "verdict": res["verdict"],
           "verdict_word": res["verdict"].split(" —")[0]}
    row.update(extra)
    return row


def screen(df, cands, cfg, outcome, leak_col, window):
    cap = A.fold_capacity(len(df), cfg)
    dump("fold_capacity.json", cap)
    feats = cands + A.noise_features(10, 10, 0.9, 1000)
    reps = A.check_series(feats, df, cfg, outcome=outcome)
    rows = A.report_rows(reps)
    rows["group"] = ["noise" if f.startswith("noise_") else "candidate" for f in rows["feature"]]
    dump("screen.csv", rows)
    # leak batch, on its own BH
    df3, l3 = A.column_leak(df, outcome, 1)
    lfeats = A.leak_controls(leak_col, 7) + [l3]
    lreps = A.check_series(lfeats, df3, cfg, outcome=outcome)
    lrows = A.report_rows(lreps)
    det = {r.name: {"leak_passed": r.leakage.passed, "n_checked": r.leakage.n_checked,
                    "n_mismatch": r.leakage.n_mismatch, "first_mismatch": r.leakage.first_mismatch}
           for r in lreps}
    lrows["n_checked"] = lrows["feature"].map(lambda f: det[f]["n_checked"])
    lrows["n_mismatch"] = lrows["feature"].map(lambda f: det[f]["n_mismatch"])
    dump("leak_controls.csv", lrows)
    dump("leak_controls_detail.json", det)
    return rows, lrows


def power(df, lengths, cfg_pc, outcome):
    out = []
    for label, n in lengths:
        d = A.head_frame(df, n) if n < len(df) else df
        pc = A.power_curve(d, STRENGTHS, SEEDS, h=1, config=cfg_pc, outcome=outcome)
        cap = A.fold_capacity(len(d), cfg_pc)[1]
        pc["length"] = label
        pc["rows"] = len(d)
        pc["rows_per_fold_after_thinning_nominal"] = cap["rows_per_fold_after_thinning"]
        hit = pc[(pc["detection"] >= 0.8) & (pc["strength"] > 0)]["strength"]
        pc["mde_strength"] = float(hit.min()) if len(hit) else None   # None = "> 0.5"
        out.append(pc)
        log("power", label, pc[["strength", "detection"]].values.tolist())
        dump("power_curve.csv", pd.concat(out, ignore_index=True))
    return pd.concat(out, ignore_index=True)


def placebo_row(rec, pool, label):
    p = A.placebos(rec, pool, n=N_PLACEBO, seed_days=2000, seed_sign=3000)
    p["arm"] = label
    return p


# ---------------------------------------------------------------------------
if DS == "bike":
    df = A.load_bike(SRC / "day.csv")
    log("rows", len(df), df["ts"].iloc[0], df["ts"].iloc[-1])
    cfg = A.general_config(horizons=(1, 7), block=14, embargo=7, folds=8,
                           permutation_n=PERM, leak_samples=LEAK)
    outcome = A.trailing("vs", 28)
    temp_anom = A.anomaly_feature("temp", 28, name="temp_anom28")
    cands = [temp_anom, A.column_feature("hum"), A.column_feature("windspeed"),
             A.column_feature("weathersit", "categorical"),
             A.column_feature("tomorrow_weekend", "binary"),
             A.momentum_feature("close", 7, name="demand_mom7"),
             dev_feature("close", 28, "demand_dev28")]
    screen(df, cands, cfg, outcome, "temp", 28)

    excess = A.trailing("excess", 28)
    arms = {"D1_warm_day": (df, lambda d: temp_anom.compute(d) > 0),
            "D2_weekday_ahead": (df, lambda d: d["tomorrow_weekend"] == 0),
            "D1_first_60_days": (A.head_frame(df, 60), lambda d: temp_anom.compute(d) > 0),
            "D1_first_365_days": (A.head_frame(df, 365), lambda d: temp_anom.compute(d) > 0)}
    audits, plac, recs = [], [], {}
    for name, (d, rule) in arms.items():
        act = rule(d)
        for cost in (150.0, 300.0, 600.0):
            rec = A.decision_record(d, act, 1, 2.0, cost, excess)
            audits.append(flat_audit(A.audit_decisions(rec), name, cost=cost,
                                     gating=cost == 300.0, rows=len(d)))
            if cost == 300.0:
                recs[name] = rec
                plac.append(placebo_row(rec, A.eligible_payoffs(d, 1, 2.0, cost, excess), name))
        log("rule", name, audits[-2]["n"], audits[-2]["verdict_word"])
    full = next(a for a in audits if a["arm"] == "D1_warm_day" and a["gating"])
    for a in audits:
        a["decisions_needed_full_sample_D1"] = full["decisions_needed_for_observed"]
    dump("decisions.csv", pd.DataFrame(audits))
    dump("placebos.csv", pd.DataFrame(plac))
    for name, rec in recs.items():
        rec.assign(arm=name).to_csv(OUT / f"decision_record_{name}.csv", index=False)

    cfg_pc = A.general_config(horizons=(1,), block=14, embargo=7, folds=8,
                              permutation_n=PERM, leak_samples=LEAK_PC)
    power(df, [("731 days", len(df)), ("365 days", 365), ("60 days", 60)], cfg_pc, outcome)

# ---------------------------------------------------------------------------
elif DS == "retail":
    if RESUME and (OUT / "retail_lines.pkl").exists():
        lines = pd.read_pickle(OUT / "retail_lines.pkl")   # same cleaned lines, saved by the first pass
        df = A.retail_daily(lines)
    else:
        if (SRC / "sheet1.csv").exists():
            raw = [pd.read_csv(SRC / f"sheet{i}.csv", dtype={"Invoice": str, "StockCode": str})
                   for i in (1, 2)]
            lines, clog = A.clean_retail(raw)
        else:
            lines, clog = A.load_retail(SRC / "online_retail_II.xlsx")
        df = A.retail_daily(lines)
        clog.update(trading_days=len(df), first=str(df["ts"].iloc[0]), last=str(df["ts"].iloc[-1]),
                    min_revenue=float(df["close"].min()))
        dump("retail_cleaning.json", clog)
        log("clean", clog)

    outcome = A.trailing("vs", 24)
    if not RESUME:
        cfg = A.general_config(horizons=(1, 6), block=12, embargo=6, folds=8,
                               permutation_n=PERM, leak_samples=LEAK)
        cands = [dev_feature("close", 24, "rev_dev24"),
                 A.momentum_feature("close", 6, name="rev_mom6"),
                 A.column_feature("n_customers"), A.column_feature("new_customer_share"),
                 A.column_feature("n_products"), A.column_feature("mean_basket"),
                 A.column_feature("uk_share"), A.column_feature("days_to_xmas"),
                 A.column_feature("weekday", "categorical")]
        screen(df, cands, cfg, outcome, "n_customers", 24)

        # R2 add a product
        audits, plac = [], []
        for cost in (50.0, 150.0, 400.0):
            rec = A.launch_record(lines, cost=cost)
            for label, r in (("R2_all_launches", rec), ("R2_first_20", rec.iloc[:20]),
                             ("R2_first_60", rec.iloc[:60])):
                rev = np.sort(r["outcome"].to_numpy())[::-1]
                audits.append(flat_audit(A.audit_decisions(r), label, cost=cost,
                                         gating=cost == 150.0,
                                         top10_revenue_share_pct=float(100 * rev[:10].sum() / rev.sum())
                                         if rev.sum() > 0 else None,
                                         zero_revenue_launches=int((r["outcome"] == 0).sum())))
                if cost == 150.0:
                    plac.append(placebo_row(r, None, label))
                    if label == "R2_all_launches":
                        r.to_csv(OUT / "launch_record.csv", index=False)
        full = next(a for a in audits if a["arm"] == "R2_all_launches" and a["gating"])
        for a in audits:
            if a["arm"].startswith("R2"):
                a["decisions_needed_full_sample"] = full["decisions_needed_for_observed"]
        log("R2", [(a["arm"], a["cost"], a["n"], a["verdict_word"]) for a in audits])

        # R4 expand? monthly and weekly growth
        mg = A.monthly_growth(lines)
        wk = lines.groupby(lines["date"].dt.to_period("W-SUN"))["revenue"].sum()
        wk = wk.iloc[1:-1]                      # partial first and last week
        wg = np.log(wk).diff().dropna()
        for label, g in (("R4_monthly_growth", mg), ("R4_weekly_growth", wg)):
            r = pd.DataFrame({"ts": g.index.astype(str), "payoff": g.to_numpy(float)})
            audits.append(flat_audit(A.audit_decisions(r), label, cost=0.0, gating=True))
            plac.append(placebo_row(r, None, label))
            r.to_csv(OUT / f"{label}.csv", index=False)
        log("R4", audits[-2]["n"], audits[-2]["verdict_word"], audits[-1]["n"], audits[-1]["verdict_word"])
        dump("decisions.csv", pd.DataFrame(audits))
        dump("placebos.csv", pd.DataFrame(plac))

    # R3 effective directions
    eff = {}
    pc = A.weekly_panel(lines, "Country", 10)
    pp = A.weekly_panel(lines, "StockCode", 30)
    # Deviation (RESULTS.md): a column with zero variance in the panel window
    # makes the correlation matrix NaN and eigvalsh fail; such columns are
    # dropped and named, and a variant refilled from the next-largest keys is
    # reported beside it.
    def nonconstant(P):
        sd = P.std()
        return P.loc[:, sd > 0], [str(c) for c in sd[~(sd > 0)].index]
    pc, pc_drop = nonconstant(pc)
    pp, pp_drop = nonconstant(pp)
    eff["top10_countries"] = {**A.effective_directions(pc), "dropped_zero_variance": pc_drop}
    eff["top30_products"] = {**A.effective_directions(pp), "dropped_zero_variance": pp_drop}
    if pp_drop:
        pp2, extra = nonconstant(A.weekly_panel(lines, "StockCode", 30 + len(pp_drop)))
        eff["top30_products_refilled"] = {**A.effective_directions(pp2),
                                          "dropped_zero_variance": extra}
    n = len(pc.dropna())
    eff["control_10_independent_noise"] = A.effective_directions(
        pd.DataFrame(np.random.default_rng(4000).standard_normal((n, 10))))
    top_country = str(lines.groupby("Country")["revenue"].sum().idxmax())
    base = pc.dropna()[top_country].to_numpy(float)
    rng = np.random.default_rng(4001)
    cop = {"real": base}
    for i in range(9):
        cop[f"copy{i}"] = base + 0.05 * base.std() * rng.standard_normal(len(base))
    eff["control_1_real_plus_9_near_copies"] = A.effective_directions(pd.DataFrame(cop))
    eff["control_copy_base_column"] = top_country
    for v in eff.values():
        if isinstance(v, dict):
            v["reaches_min_directions_3"] = bool(v.get("effective_directions", 0) >= 3.0)
    dump("effective_directions.json", eff)

    cfg_pc = A.general_config(horizons=(1,), block=12, embargo=6, folds=8,
                              permutation_n=PERM, leak_samples=LEAK_PC)
    power(df, [(f"{len(df)} trading days", len(df)), ("60 trading days", 60)], cfg_pc, outcome)

log("done")
