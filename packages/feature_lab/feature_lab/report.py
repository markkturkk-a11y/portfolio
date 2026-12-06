# feature_lab/feature_lab/report.py
from __future__ import annotations
import json, hashlib
from dataclasses import asdict
from pathlib import Path
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import pandas as pd, yaml

def dataset_manifest(df: pd.DataFrame, symbol: str, tf: str) -> dict:
    sha1 = hashlib.sha1(df["close"].to_numpy().tobytes()).hexdigest()
    return {"symbol": symbol, "tf": tf, "rows": int(len(df)),
            "start": str(df["ts"].iloc[0]), "end": str(df["ts"].iloc[-1]),
            "sha1": sha1}

def _results_dict(report) -> dict:
    return {"name": report.name, "kind": report.kind, "mode": report.mode,
            "verdict": report.verdict.level, "reasons": report.verdict.reasons,
            "ic_primary": report.ic_primary,
            "leakage": asdict(report.leakage),
            "per_horizon": report.per_horizon}

def write_run(run_dir: str, report, config: dict, data_manifest: dict) -> None:
    d = Path(run_dir)
    (d / "plots").mkdir(parents=True, exist_ok=True)
    (d / "config.yaml").write_text(yaml.safe_dump(config, sort_keys=False))
    (d / "data_manifest.json").write_text(json.dumps(data_manifest, indent=2))
    (d / "results.json").write_text(json.dumps(_results_dict(report), indent=2))
    # IC-by-fold plot for the primary horizon
    primary = config["horizons"][0]
    fold_ics = report.per_horizon[primary]["fold_ics"]
    fig, ax = plt.subplots(figsize=(6, 3))
    ax.bar(range(len(fold_ics)), fold_ics)
    ax.axhline(0, color="k", lw=0.8)
    ax.set_title(f"{report.name} — IC by fold (h={primary})")
    ax.set_xlabel("fold"); ax.set_ylabel("IC")
    fig.tight_layout(); fig.savefig(d / "plots" / "ic_by_fold.png", dpi=90)
    plt.close(fig)
    # IC-by-regime (by-year) plot for the primary horizon; skip gracefully if empty
    by_year = (report.per_horizon[primary].get("regime_ics") or {}).get("by_year", {})
    regime_pairs = [(k, v) for k, v in by_year.items() if v is not None]
    if regime_pairs:
        fig, ax = plt.subplots(figsize=(6, 3))
        ax.bar([p[0] for p in regime_pairs], [p[1] for p in regime_pairs])
        ax.axhline(0, color="k", lw=0.8)
        ax.set_title(f"{report.name} — IC by year (h={primary})")
        ax.set_xlabel("year"); ax.set_ylabel("IC")
        fig.tight_layout(); fig.savefig(d / "plots" / "ic_by_regime.png", dpi=90)
        plt.close(fig)
    # markdown report card
    ph = report.per_horizon
    lines = [f"# Feature report: {report.name}", "",
             f"**VERDICT: {report.verdict.level}**", ""]
    if report.verdict.reasons:
        lines += ["Reasons:", *[f"- {r}" for r in report.verdict.reasons], ""]
    lines += [f"- kind: `{report.kind}`  |  mode: `{report.mode}`",
              f"- leakage: {'PASS' if report.leakage.passed else 'FAIL'} "
              f"({report.leakage.n_checked} points, {report.leakage.n_mismatch} mismatches)",
              f"- dataset: {data_manifest['symbol']} {data_manifest['tf']} "
              f"{data_manifest['rows']} bars ({data_manifest['start']} .. {data_manifest['end']})",
              "", "## IC by horizon", "",
              "| horizon | mean IC | p-value | verdict | folds |",
              "|---|---|---|---|---|"]
    for h, r in ph.items():
        lines.append(f"| {h} | {r['ic_mean']} | {r['pvalue']} | "
                     f"{r.get('verdict', '')} | {r['fold_ics']} |")
    lines += ["", "![IC by fold](plots/ic_by_fold.png)", ""]
    # regime-robustness section: primary horizon's by_year / by_time buckets
    lines += ["## Regime robustness", ""]
    regime = report.per_horizon[primary].get("regime_ics") or {}
    if regime:
        for label, key in (("By year", "by_year"), ("By time", "by_time")):
            buckets = regime.get(key, {})
            lines += [f"### {label}", "", "| bucket | IC |", "|---|---|"]
            for bkt, ic in buckets.items():
                lines.append(f"| {bkt} | {ic} |")
            lines.append("")
        if regime_pairs:
            lines += ["![IC by regime](plots/ic_by_regime.png)", ""]
    else:
        lines += ["(full mode only)", ""]
    (d / "report.md").write_text("\n".join(lines))
