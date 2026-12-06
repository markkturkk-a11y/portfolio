"""Price of each injected error in run1 (PLAN part 2a), one table. Written AFTER the single run (2026-11-01); it only
re-reads frozen run1 outputs and computes differences, so it adds no new test and changes no verdict.

Inputs:  results/run1/run_bugs/{bugs.csv, scanner.csv}, results/run1/posthoc/p5_i7_naive_vs_deflated.csv,
         results/run1/run_ml/strategies.csv (buy & hold Sharpe at the bug runner's cost).
Outputs: results/run1/post/error_prices/{error_prices.csv, error_prices.md}

For I1-I5 the price is the rank IC (h = 5) and the annual Sharpe after costs, clean -> buggy; for I6 the barrier win
rate and mean trade return; for I7 the Sharpe the buggy pipeline reports (best of the family, called out-of-sample)
with its naive PSR, next to the Deflated Sharpe over the family; for I8 the yearly-return Sharpe next to the daily
annualised one. GSPC62 (^GSPC 1962-1993) is not a primary asset (its opens are not real prices, D2).

    python bench/post/error_prices.py
"""
from __future__ import annotations

import json
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
RUN = ROOT / "bench" / "results" / "run1"
OUT = RUN / "post" / "error_prices"
ASSETS = ("SPY", "QQQ", "GSPC62")
IC_BUGS = ("I1", "I2", "I3", "I4", "I5")
NOTE = ("post-hoc re-presentation of frozen run1 outputs (written 2026-11-01); differences only, no new test; "
        "changes no verdict")


def _row(b: pd.DataFrame, bug: str, asset: str, version: str) -> pd.Series:
    r = b[(b["bug"] == bug) & (b["asset"] == asset) & (b["version"] == version)]
    if len(r) != 1:
        raise ValueError(f"expected one row for {bug} {asset} {version}, got {len(r)}")
    return r.iloc[0]


def _scanner(path: Path) -> dict[str, dict]:
    s = pd.read_csv(path)
    return {r["bug"]: {"hits": int(r["hits"]), "rules": "" if pd.isna(r["rule_tags"]) else str(r["rule_tags"])}
            for _, r in s.iterrows()}


def _bh_sharpe(strategies: pd.DataFrame, cost_bp: float) -> dict[str, float]:
    s = strategies[strategies["cost_bp"] == cost_bp]
    return {a: float(s.loc[s["asset"] == a, "bh_sharpe"].iloc[0]) for a in s["asset"].unique()}


def price_table(bugs: pd.DataFrame, scanner: dict, p5: pd.DataFrame, bh: dict) -> pd.DataFrame:
    """Long table: one row per (bug, asset, metric) with clean, buggy and their difference."""
    rows = []

    def add(bug, asset, metric, clean, buggy, significant=None, note=""):
        rows.append({"bug": bug, "asset": asset, "metric": metric, "clean": clean, "buggy": buggy,
                     "diff": None if clean is None or buggy is None else buggy - clean,
                     "buggy_significant": significant, "scanner_hits": scanner[bug]["hits"],
                     "scanner_rules": scanner[bug]["rules"], "note": note})

    for asset in ASSETS:
        for bug in IC_BUGS:
            c, g = _row(bugs, bug, asset, "clean"), _row(bugs, bug, asset, "buggy")
            add(bug, asset, "rank IC h=5", float(c["ic_mean"]), float(g["ic_mean"]), bool(g["bh_sig"]))
            add(bug, asset, "Sharpe (annual, after costs)", float(c["sharpe_ann"]), float(g["sharpe_ann"]))
        c, g = _row(bugs, "I6", asset, "clean"), _row(bugs, "I6", asset, "buggy")
        add("I6", asset, "barrier win rate", float(c["win_rate"]), float(g["win_rate"]))
        add("I6", asset, "mean trade return (bp)", float(c["mean_ret_bp"]), float(g["mean_ret_bp"]))
        c, g = _row(bugs, "I7", asset, "clean"), _row(bugs, "I7", asset, "selected")
        add("I7", asset, "Sharpe reported (best of family)", float(c["sharpe_ann"]), float(g["sharpe_reported"]),
            note=f"family {int(g['family_n'])}; buy & hold {bh[asset]:.3f}")
        add("I7", asset, "Deflated Sharpe of the selected variant", None, float(g["dsr_excess"]),
            note="pre-registered measure (vs buy & hold, N = family)")
        p = p5[p5["asset"] == asset]
        if len(p) == 1:
            add("I7", asset, "naive PSR of the selected variant (N = 1)", None, float(p["naive_psr_raw_vs_0"].iloc[0]),
                note="what the buggy pipeline would claim (post-hoc P5)")
        c, g = _row(bugs, "I8", asset, "clean"), _row(bugs, "I8", asset, "buggy")
        add("I8", asset, "Sharpe: yearly returns vs daily annualised", float(c["sharpe_reported"]),
            float(g["sharpe_reported"]), note="reporting check, no verdict")
    return pd.DataFrame(rows)


def _f(x, nd=3) -> str:
    if x is None or (isinstance(x, float) and pd.isna(x)):
        return "—"
    return f"{x:+.{nd}f}" if nd and abs(x) < 1e6 else str(x)


def _cell(t: pd.DataFrame, bug: str, asset: str, metric: str) -> str:
    r = t[(t["bug"] == bug) & (t["asset"] == asset) & (t["metric"] == metric)]
    if r.empty:
        return "—"
    r = r.iloc[0]
    star = " *" if r["buggy_significant"] is True else ""
    nd = 4 if "PSR" in metric else 3                       # 0.9997 must not print as 1.000
    if r["clean"] is None or pd.isna(r["clean"]):
        return f"{r['buggy']:.{nd}f}"
    return f"{r['clean']:.3f} → {r['buggy']:.3f}{star}"


def markdown(t: pd.DataFrame, descriptions: dict[str, str], bh: dict[str, float], run: dict) -> str:
    metrics = [("rank IC h=5", IC_BUGS), ("Sharpe (annual, after costs)", IC_BUGS),
               ("barrier win rate", ("I6",)), ("mean trade return (bp)", ("I6",)),
               ("Sharpe reported (best of family)", ("I7",)), ("naive PSR of the selected variant (N = 1)", ("I7",)),
               ("Deflated Sharpe of the selected variant", ("I7",)),
               ("Sharpe: yearly returns vs daily annualised", ("I8",))]
    lines = ["# Price of each injected error (run1)", "", f"_{NOTE}._", "",
             "Clean → buggy. `*` = the buggy rank IC is BH-significant in the run1 family. GSPC62 is not primary.", "",
             "| error | what is wrong | metric | SPY | QQQ | GSPC62 | scanner |", "|---|---|---|---|---|---|---|"]
    for metric, bugs in metrics:
        for bug in bugs:
            r = t[(t["bug"] == bug)].iloc[0]
            scan = f"{int(r['scanner_hits'])} ({r['scanner_rules']})" if r["scanner_hits"] else "missed"
            lines.append(f"| {bug} | {descriptions[bug]} | {metric} | " +
                         " | ".join(_cell(t, bug, a, metric) for a in ASSETS) + f" | {scan} |")
    caught = sorted(b for b in descriptions if t[t["bug"] == b]["scanner_hits"].iloc[0] > 0)
    lines += ["", "Notes:", "",
              f"- Sharpe = the bug runner's strategy (horizon {run['horizon']}, cost {run['cost_bp']:g} bp; SPY and QQQ "
              "trade at the next open, GSPC62 at the next close). Buy & hold Sharpe at the same cost: "
              + ", ".join(f"{a} {bh[a]:.3f}" for a in ASSETS if a in bh) + ".",
              "- I7: the clean column is the pre-registered model; the buggy one is the best of the family chosen on "
              "the test period. The Deflated Sharpe is the pre-registered measure; the naive PSR (N = 1) is what the "
              "buggy pipeline would claim (post-hoc P5).",
              "- I8 is a reporting check and has no verdict.",
              "- GSPC62: the clean IC is already 0.105 (old index data are known to carry stale-price "
              "autocorrelation; RUN.md H9), and I1 lowers it. The price of an error depends on the data.", "",
              f"Scanner (leakcheck) recall on the injected code: {len(caught)} of {len(descriptions)} "
              f"({', '.join(caught)}). False positives on clean code: packages/leakcheck/EVAL.md (2.32 hits per 1000 "
              "lines) and DEVIATIONS R1 (13 hits on the bench code, 0 leaks).", ""]
    return "\n".join(lines)


def main() -> None:
    bugs = pd.read_csv(RUN / "run_bugs" / "bugs.csv")
    scanner = _scanner(RUN / "run_bugs" / "scanner.csv")
    p5 = pd.read_csv(RUN / "posthoc" / "p5_i7_naive_vs_deflated.csv")
    run = json.loads((RUN / "run_bugs" / "summary.json").read_text())
    bh = _bh_sharpe(pd.read_csv(RUN / "run_ml" / "strategies.csv"), float(run["cost_bp"]))
    t = price_table(bugs, scanner, p5, bh)
    desc = {b: str(bugs.loc[bugs["bug"] == b, "description"].iloc[0]) for b in sorted(scanner)}
    OUT.mkdir(parents=True, exist_ok=True)
    t.to_csv(OUT / "error_prices.csv", index=False)
    (OUT / "error_prices.md").write_text(markdown(t, desc, bh, run), encoding="utf-8")
    print(f"wrote {OUT / 'error_prices.csv'} and error_prices.md ({len(t)} rows)")


if __name__ == "__main__":
    main()
