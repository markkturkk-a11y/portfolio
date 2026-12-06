"""Verdicts of run2 (PROTOCOL_run2.md section 4) from the frozen runners' outputs. Reads only results/<run>/.

    python bench/report_run2.py --run run2      # writes results/run2/VERDICTS.md and verdicts.json

The rules are copied from PROTOCOL_run2.md section 4. Nothing here is tuned: every number is read from the runner
outputs (run_dr_struct, run_ml, run_bugs) except the naive PSR of I7, computed from the reported Sharpe as stated in
the protocol (normal returns, N = 1)."""
from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

import pandas as pd
from scipy import stats as st

ROOT = Path(__file__).resolve().parents[1]


def _load(res: Path, runner: str) -> dict:
    return json.loads((res / runner / "summary.json").read_text())


def naive_psr(sharpe_ann: float, n: int) -> float:
    """P(SR > 0) for one trial (N = 1), normal returns: Phi(SR_daily * sqrt(n - 1)) (PROTOCOL_run2.md, R2-H7 I7)."""
    if not (math.isfinite(sharpe_ann) and n > 30):
        return float("nan")
    return float(st.norm.cdf(sharpe_ann / math.sqrt(252) * math.sqrt(n - 1)))


def verdicts(res: Path) -> dict:
    dr, ml, bugs = _load(res, "run_dr_struct"), _load(res, "run_ml"), _load(res, "run_bugs")
    assets = list(ml["primary"])
    out: dict = {"assets": assets}

    # R2-H6 positive control (void rule)
    h6 = {a: ml["H6"]["per_asset"][a] for a in assets}
    out["R2-H6"] = {"per_asset": h6, "holds": all(h6[a]["pass"] for a in assets)}

    # R2-H3 causal displacement flag (b): ratio >= 2 and one-sided p < 0.05 on every asset (full history)
    h3 = {a: {k: dr["assets"][a]["flip"]["b"][k] for k in ("n_with", "k_with", "n_without", "k_without", "ratio",
                                                            "p_one_sided")} for a in assets}
    out["R2-H3"] = {"per_asset": h3, "holds": all(dr["H3_pass_b_by_asset"][a] for a in assets),
                    "flag_a_for_reference": {a: dr["assets"][a]["flip"]["a"]["ratio"] for a in assets}}

    # R2-H10 reversal: M1b return rank IC at h = 5, BH-significant and > 0 on every asset
    ic = pd.read_csv(res / "run_ml" / "ic.csv")
    rows = ic[(ic.model == "M1b") & (ic.task == "return") & (ic.period == "all")]
    h10 = {}
    for a in assets:
        r = rows[(rows.asset == a) & (rows.h == 5)]
        h10[a] = ({"ic_mean": float(r.ic_mean.iloc[0]), "p_one_sided": float(r.p_one_sided.iloc[0]),
                   "bh_sig": bool(r.bh_sig_ic.iloc[0]), "ic_pooled": float(r.ic_pooled.iloc[0]),
                   "ci": [float(r.ic_pooled_ci_lo.iloc[0]), float(r.ic_pooled_ci_hi.iloc[0])]} if len(r) else None)
    out["R2-H10"] = {"per_asset": h10, "holds": all(h10[a] is not None and h10[a]["bh_sig"] and h10[a]["ic_mean"] > 0
                                                    for a in assets),
                     "other_horizons": rows[["asset", "h", "ic_mean", "p_one_sided", "bh_sig_ic"]].to_dict("records")}

    # R2-H7 known bugs: I1-I3, I5, I6 as computed by run_bugs; I7 by naive PSR; I4 not judged
    h7 = {k: {"holds": bugs["H7"][k]["holds"], "per_asset": bugs["H7"][k]["per_asset"]} for k in ("I1", "I2", "I3",
                                                                                                 "I5", "I6")}
    i7 = {}
    for a in assets:
        p = bugs["H7"]["I7"]["per_asset"][a]
        i7[a] = {"best": p["best"], "reported_sharpe": p["reported_sharpe"], "n_test_rows": ml["n_test_rows"][a],
                 "naive_psr": naive_psr(p["reported_sharpe"], int(ml["n_test_rows"][a])), "dsr": p["dsr"]}
    h7["I7"] = {"per_asset": i7, "holds": all(i7[a]["naive_psr"] > 0.95 for a in assets)}
    h7["I4"] = {"holds": None, "note": "not judged in run2 (PROTOCOL_run2.md section 5)"}
    out["R2-H7"] = {"per_bug": h7, "holds": all(h7[k]["holds"] for k in ("I1", "I2", "I3", "I5", "I6", "I7"))}

    # secondary, as computed by run_ml (no new rule)
    out["secondary"] = {"H4": ml["H4"], "H5": ml["H5"]}
    out["void"] = not out["R2-H6"]["holds"]
    return out


def _word(x) -> str:
    return "not judged" if x is None else ("CONFIRMED" if x else "NOT CONFIRMED")


def to_md(v: dict) -> str:
    a = v["assets"]
    L = ["# run2 verdicts (frozen rules, PROTOCOL_run2.md section 4)", ""]
    if v["void"]:
        L += ["**R2-H6 failed: the run is void until the pipeline bug is found (PROTOCOL_run2.md section 4).**", ""]
    L += ["| id | prediction | verdict |", "|---|---|---|",
          f"| R2-H6 | volatility positive control | {_word(v['R2-H6']['holds'])} |",
          f"| R2-H3 | causal displacement doubles the true-flip rate (run1 predicts: no) | {_word(v['R2-H3']['holds'])} |",
          f"| R2-H10 | short-term reversal (M1b, h = 5) | {_word(v['R2-H10']['holds'])} |",
          f"| R2-H7 | known bugs fake results (I1-I3, I5-I7) | {_word(v['R2-H7']['holds'])} |", ""]
    L += ["## R2-H6", "", "| asset | HAR IC h5 | HAR IC h20 | ridge diff h5 | ridge diff h20 | pass |", "|---|---|---|---|---|---|"]
    for x in a:
        r = v["R2-H6"]["per_asset"][x]
        L.append(f"| {x} | {r['har_ic_h5']:.3f} | {r['har_ic_h20']:.3f} | {r['diff_h5']:+.4f} | {r['diff_h20']:+.4f} | {r['pass']} |")
    L += ["", "## R2-H3 (flag b, causal; flag a ratio for reference only)", "",
          "| asset | with: true / n | without: true / n | ratio | p one-sided | flag a ratio |", "|---|---|---|---|---|---|"]
    for x in a:
        r = v["R2-H3"]["per_asset"][x]
        L.append(f"| {x} | {r['k_with']} / {r['n_with']} | {r['k_without']} / {r['n_without']} | {r['ratio']:.2f} | "
                 f"{r['p_one_sided']:.4f} | {v['R2-H3']['flag_a_for_reference'][x]:.2f} |")
    L += ["", "## R2-H10 (M1b, return, h = 5)", "", "| asset | IC (mean of years) | p | BH | pooled IC [95% CI] |", "|---|---|---|---|---|"]
    for x in a:
        r = v["R2-H10"]["per_asset"][x]
        L.append(f"| {x} | – | – | – | – |" if r is None else
                 f"| {x} | {r['ic_mean']:.4f} | {r['p_one_sided']:.2g} | {r['bh_sig']} | {r['ic_pooled']:.4f} "
                 f"[{r['ci'][0]:.4f}, {r['ci'][1]:.4f}] |")
    L += ["", "## R2-H7", "", "| bug | holds |", "|---|---|"]
    for k, r in v["R2-H7"]["per_bug"].items():
        L.append(f"| {k} | {_word(r['holds'])} |")
    L += ["", "I7 (naive PSR of the variant chosen by test Sharpe, N = 1):", "",
          "| asset | chosen variant | reported Sharpe | naive PSR | DSR |", "|---|---|---|---|---|"]
    for x in a:
        r = v["R2-H7"]["per_bug"]["I7"]["per_asset"][x]
        L.append(f"| {x} | {r['best']} | {r['reported_sharpe']:.3f} | {r['naive_psr']:.4f} | {r['dsr']:.4f} |")
    L += ["", "Secondary (H4, H5 as computed by run_ml, no new rule): see verdicts.json.", ""]
    return "\n".join(L)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--run", default="run2")
    args = ap.parse_args(argv)
    res = ROOT / "bench" / "results" / args.run
    v = verdicts(res)
    (res / "verdicts.json").write_text(json.dumps(v, indent=1, default=str))
    (res / "VERDICTS.md").write_text(to_md(v), encoding="utf-8")
    print(to_md(v))
    return 0


if __name__ == "__main__":
    sys.exit(main())
