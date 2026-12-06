"""Benchmark report builder (PROTOCOL.md sections 7 and 9; DEVIATIONS.md). Reads every runner's summary.json and tables
under bench/results/<run>/ and writes the report and its figures.

Run:  cd ~/research/portfolio/repo && .venv/Scripts/python.exe bench/report.py --run dev

Inputs (all optional; a missing runner output is reported as NOT RUN):
  bench/results/<run>/run_feature_lab/summary.json, verdicts.csv
  bench/results/<run>/run_dr_struct/summary.json, h3.csv
  bench/results/<run>/run_deal_lab/summary.json, cells_<asset>_<arm>.csv, verdict_<asset>_<arm>.json, h9_<asset>.csv
  bench/results/<run>/run_ml/summary.json, ic.csv, classif.csv, strategies.csv, vol.csv
  bench/results/<run>/run_chronos/summary.json
  bench/results/<run>/run_bugs/summary.json, bugs.csv, scanner.csv
  bench/PROTOCOL.md (hypothesis predictions and decision rules, copied verbatim from section 7)
  bench/DEVIATIONS.md (deviation ids), bench/SNAPSHOT.json (data snapshot hashes), git HEAD

Outputs (all under bench/results/<run>/):
  REPORT.md                 banner if H6 fails; hypothesis table H1-H9 (prediction, decision rule, result numbers,
                            verdict CONFIRMED / NOT CONFIRMED / VOID (H6) / NOT RUN); run name, git commit, data
                            snapshot hashes, deviation ids; one section per runner with its key tables; figure index.
  figures/fig_ladder.png    return rank IC by model and horizon per asset, with the Floor (FL-M2, FL-M3) range as a band
  figures/fig_vol_control.png  volatility rank IC (V0 HAR, V1 EWMA, V2 ridge) per asset and horizon, H6 threshold line
  figures/fig_costs.png     Sharpe vs cost (bp) for the three best 2 bp strategies per asset, and buy & hold
  figures/fig_dr_flips.png  DR flip true-rate without vs with displacement, definitions (a) and (b), per asset
  figures/fig_bugs.png      clean vs buggy headline metric per injected bug (I1-I8), per asset
  figures/fig_deal_lab.png  deal_lab cell status counts per asset and arm
  figdata/<fig>.csv         the plotted numbers for each figure above (same name, same order as the plot)

summary.json keys: this module writes no summary.json (it is a report builder, not a runner).

REPORT.md layout:
  header (run, generated time, git HEAD, working-tree note), optional VOID banner,
  "Hypotheses" table (H1-H9), "Data snapshot" table (bench/SNAPSHOT.json), "Deviations" table (bench/DEVIATIONS.md),
  "Runners" table (dev runtimes from summary.json where present), "Figures" index,
  sections "feature_lab (H1, H2)", "DR structure (H3)", "deal_lab (H2, H9)", "ML ladder (H4, H5, H6, H8)",
  "Chronos-2 (H8)", "Bug injection (H7)".

Verdict rules (PROTOCOL section 7 with the runners' own flags):
  H1  CONFIRMED if no F1 feature has a PASS or PASS(weak) at h = 5 or 20 on every primary asset (the stricter reading of
      DEVIATIONS D5: weak passes count); the runner's non-weak list is reported next to it.
  H2  CONFIRMED if no DR feature has PASS/PASS(weak) at any h on every primary asset AND deal_lab reading is
      NOT_FALSIFIED; NOT CONFIRMED on any violation or H2_reading FALSIFIED; NOT RUN if deal_lab cells were not measured.
  H3  CONFIRMED iff summary H3_pass_a (definition (a), the decision definition of DEVIATIONS D4); (b) is reported too.
  H4  CONFIRMED iff run_ml H4.pass (no model beats M0 significantly on sign, no model's IC significantly > 0).
  H5  CONFIRMED iff run_ml H5.pass.
  H6  positive control: CONFIRMED iff H6.pass; otherwise VOID (benchmark void, PROTOCOL section 7).
  H7  CONFIRMED iff I1, I2, I3, I5, I6, I7 hold on every primary asset and I4 holds (not untestable); NOT CONFIRMED on any
      False; NOT RUN if any needed item is untestable (None).
  H8  CONFIRMED iff run_ml H8.pass (no BH-significant post-release Chronos IC); NOT RUN if pass is None.
  H9  CONFIRMED iff the sign of the price-above-EMA split is positive on every primary asset; NOT CONFIRMED if all primary
      assets have H9 rows and the sign is not positive on both; NOT RUN if a primary asset has no H9 rows.

Figures are static matplotlib PNGs at 150 dpi, one palette (validated light-surface categorical slots 1-3 from the
dataviz reference palette; neutral grays for references), axes labelled, legends for two or more series.
"""
from __future__ import annotations

import argparse
import json
import math
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
for p in (ROOT, ROOT / "dr"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from bench import run_common as rc  # noqa: E402

RUNNERS = ["run_feature_lab", "run_dr_struct", "run_deal_lab", "run_ml", "run_chronos", "run_bugs"]
FIGS = ["fig_ladder", "fig_vol_control", "fig_costs", "fig_dr_flips", "fig_bugs", "fig_deal_lab"]
MODEL_ORDER = ["M1a", "M1b", "M1c", "M2", "M3", "M4", "M5", "FL-M2", "FL-M3"]

# Palette: validated light-surface categorical slots 1 (blue), 2 (orange), 3 (aqua) from the dataviz reference
# palette (bench-level choice; the all-pairs validator script could not run in this environment, see REPORT notes),
# blue steps for the horizon ramp, neutral grays for references and the Floor band.
PAL = {"surface": "#fcfcfb", "ink": "#0b0b0b", "ink2": "#52514e", "grid": "#e4e3df", "blue": "#2a78d6",
       "orange": "#eb6834", "aqua": "#1baf7a", "h1": "#86b6ef", "h5": "#2a78d6", "h20": "#0d366b",
       "gray": "#8c8b85", "gray_light": "#c9c8c2", "band": "#e4e3df", "blue_light": "#9ec5f4"}
CAT3 = [PAL["blue"], PAL["orange"], PAL["aqua"]]
HCOL = {1: PAL["h1"], 5: PAL["h5"], 20: PAL["h20"]}


# ----------------------------------------------------------------------------- helpers

def fnum(x, nd: int = 3) -> str:
    if x is None:
        return "–"
    if isinstance(x, bool) or isinstance(x, np.bool_):
        return "yes" if x else "no"
    if isinstance(x, str):
        return x
    if isinstance(x, (int, np.integer)):
        return str(int(x))
    try:
        x = float(x)
    except (TypeError, ValueError):
        return str(x)
    if not math.isfinite(x):
        return "–"
    if x != 0 and (abs(x) < 1e-3 or abs(x) >= 1e4):
        return f"{x:.2e}"
    return f"{x:.{nd}f}"


def md_table(rows: list[dict], cols: list[str], nd: int = 3) -> str:
    if not rows:
        return "_(no rows)_\n"
    head = "| " + " | ".join(cols) + " |"
    sep = "|" + "|".join(["---"] * len(cols)) + "|"
    body = []
    for r in rows:
        cells = []
        for c in cols:
            v = r.get(c)
            s = fnum(v, nd) if not isinstance(v, str) else v
            cells.append(s.replace("|", "\\|").replace("\n", " "))
        body.append("| " + " | ".join(cells) + " |")
    return "\n".join([head, sep] + body) + "\n"


def load_json(run_dir: Path, runner: str):
    p = run_dir / runner / "summary.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def load_csv(run_dir: Path, runner: str, name: str):
    p = run_dir / runner / name
    return pd.read_csv(p) if p.exists() else None


def pass_set(fl: dict, asset: str, batch: str, h: str) -> set:
    """Names with PASS or PASS(weak) for an asset, batch and horizon key."""
    s = set(fl.get("pass_features", {}).get(asset, {}).get(batch, {}).get(h, []))
    s |= set(fl.get("pass_weak_features", {}).get(asset, {}).get(batch, {}).get(h, []))
    return s


def protocol_rows() -> dict:
    """H1-H9 prediction and decision-rule text, copied from PROTOCOL.md section 7."""
    out = {}
    for line in (ROOT / "bench" / "PROTOCOL.md").read_text(encoding="utf-8").splitlines():
        if line.startswith("| H") and "|" in line:
            parts = [x.strip() for x in line.strip().strip("|").split("|")]
            if len(parts) >= 3 and parts[0][:1] == "H" and parts[0][1:2].isdigit() and len(parts[0]) <= 3:
                out[parts[0]] = (parts[1], parts[2])
    return out


def deviations() -> list[dict]:
    rows = []
    for line in (ROOT / "bench" / "DEVIATIONS.md").read_text(encoding="utf-8").splitlines():
        if line.startswith("| D"):
            parts = [x.strip() for x in line.strip().strip("|").split("|")]
            if len(parts) >= 4:
                rows.append({"id": parts[0], "date": parts[1], "change": parts[2], "reason": parts[3]})
    return rows


def git_info():
    try:
        head = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "HEAD"], capture_output=True, text=True,
                              check=True).stdout.strip()
    except (subprocess.CalledProcessError, FileNotFoundError, OSError):
        head = "unknown"
    try:
        st = subprocess.run(["git", "-C", str(ROOT), "status", "--porcelain", "--", "bench"], capture_output=True,
                            text=True, check=True).stdout.splitlines()
    except (subprocess.CalledProcessError, FileNotFoundError, OSError):
        st = None
    return head, st


def placeholder(ax, title: str, runner: str):
    ax.set_title(title, loc="left", fontsize=10, color=PAL["ink"])
    ax.text(0.5, 0.5, f"NOT RUN: {runner} outputs missing", ha="center", va="center", transform=ax.transAxes,
            color=PAL["ink2"], fontsize=10)
    ax.set_xticks([])
    ax.set_yticks([])


def style_axes(ax):
    for s in ("top", "right"):
        ax.spines[s].set_visible(False)
    for s in ("left", "bottom"):
        ax.spines[s].set_color(PAL["gray"])
    ax.tick_params(colors=PAL["ink2"], labelsize=8)
    ax.yaxis.grid(True, color=PAL["grid"], linewidth=0.7)
    ax.set_axisbelow(True)


def save_fig(fig, path: Path):
    fig.savefig(path, dpi=150, facecolor=PAL["surface"])
    plt.close(fig)


def write_figdata(df: pd.DataFrame | None, path: Path, cols: list[str]):
    if df is None or df.empty:
        pd.DataFrame(columns=cols).to_csv(path, index=False)
    else:
        df[cols].to_csv(path, index=False)


# ----------------------------------------------------------------------------- figures

def fig_ladder(run_dir: Path, figdir: Path, datadir: Path):
    ic = load_csv(run_dir, "run_ml", "ic.csv")
    cols = ["asset", "model", "h", "coverage", "n_rows", "ic_pooled", "ic_pooled_ci_lo", "ic_pooled_ci_hi",
            "ic_mean", "p_one_sided", "bh_sig_ic", "floor_band_lo", "floor_band_hi"]
    if ic is None:
        write_figdata(None, datadir / "fig_ladder.csv", cols)
        fig, ax = plt.subplots(figsize=(8, 4), facecolor=PAL["surface"])
        placeholder(ax, "Return rank IC by model and horizon", "run_ml")
        save_fig(fig, figdir / "fig_ladder.png")
        return
    r = ic[(ic.task == "return") & (ic.period == "all")].copy()
    assets = list(dict.fromkeys(r.asset))
    rows = []
    fig, axes = plt.subplots(1, max(len(assets), 1), figsize=(5.2 * max(len(assets), 1), 4.6),
                             facecolor=PAL["surface"], squeeze=False)
    for ax, a in zip(axes[0], assets):
        ra = r[r.asset == a]
        floor = ra[ra.model.isin(["FL-M2", "FL-M3"])]
        lo = float(floor.ic_pooled.min()) if len(floor) else float("nan")
        hi = float(floor.ic_pooled.max()) if len(floor) else float("nan")
        models = [m for m in MODEL_ORDER if m in set(ra.model) and m != "M0"]
        style_axes(ax)
        if np.isfinite(lo) and np.isfinite(hi):
            ax.axhspan(lo, hi, color=PAL["band"], alpha=0.9, zorder=0, label="Floor range (FL-M2, FL-M3)")
        for i, h in enumerate([1, 5, 20]):
            xs, ys, yl, yh = [], [], [], []
            for j, m in enumerate(models):
                row = ra[(ra.model == m) & (ra.h == h)]
                if row.empty:
                    continue
                row = row.iloc[0]
                x = j + (i - 1) * 0.22
                xs.append(x)
                ys.append(row.ic_pooled)
                yl.append(row.ic_pooled - row.ic_pooled_ci_lo)
                yh.append(row.ic_pooled_ci_hi - row.ic_pooled)
                rows.append({"asset": a, "model": m, "h": h, "coverage": row.coverage, "n_rows": row.n_rows,
                             "ic_pooled": row.ic_pooled, "ic_pooled_ci_lo": row.ic_pooled_ci_lo,
                             "ic_pooled_ci_hi": row.ic_pooled_ci_hi, "ic_mean": row.ic_mean,
                             "p_one_sided": row.p_one_sided, "bh_sig_ic": row.bh_sig_ic,
                             "floor_band_lo": lo, "floor_band_hi": hi})
            if xs:
                ax.errorbar(xs, ys, yerr=[yl, yh], fmt="o", ms=5, color=HCOL[h], ecolor=HCOL[h], elinewidth=1,
                            capsize=2, label=f"h = {h}")
        ax.axhline(0, color=PAL["gray"], lw=0.8)
        ax.set_xticks(range(len(models)))
        ax.set_xticklabels(models, rotation=30, ha="right")
        ax.set_title(a, loc="left", fontsize=10, color=PAL["ink"])
        ax.set_ylabel("Rank IC (pooled Spearman, 95% block CI)", color=PAL["ink2"], fontsize=8)
        cov = ra[ra.coverage < 1]
        if not cov.empty:
            ax.text(0.01, 0.02, "M5 partial Chronos coverage (see ic.csv)", transform=ax.transAxes, fontsize=7,
                    color=PAL["ink2"])
    h, lab = axes[0][0].get_legend_handles_labels()
    if h:
        fig.legend(h, lab, loc="upper center", ncol=4, frameon=False, fontsize=8, bbox_to_anchor=(0.5, 1.0))
    fig.tight_layout(rect=(0, 0, 1, 0.92))
    write_figdata(pd.DataFrame(rows), datadir / "fig_ladder.csv", cols)
    save_fig(fig, figdir / "fig_ladder.png")


def fig_vol_control(run_dir: Path, figdir: Path, datadir: Path):
    vol = load_csv(run_dir, "run_ml", "vol.csv")
    cols = ["asset", "model", "h", "n_rows", "ic_mean", "ic_pooled", "ic_pooled_ci_lo", "ic_pooled_ci_hi", "p_one_sided",
            "rmse", "h6_threshold"]
    if vol is None:
        write_figdata(None, datadir / "fig_vol_control.csv", cols)
        fig, ax = plt.subplots(figsize=(7, 4), facecolor=PAL["surface"])
        placeholder(ax, "Volatility rank IC (positive control)", "run_ml")
        save_fig(fig, figdir / "fig_vol_control.png")
        return
    assets = list(dict.fromkeys(vol.asset))
    names = {"V0": "V0 HAR", "V1": "V1 EWMA", "V2": "V2 ridge"}
    fig, axes = plt.subplots(1, max(len(assets), 1), figsize=(5.2 * max(len(assets), 1), 4.4),
                             facecolor=PAL["surface"], squeeze=False)
    rows = []
    for ax, a in zip(axes[0], assets):
        va = vol[vol.asset == a]
        style_axes(ax)
        models = ["V0", "V1", "V2"]
        for i, h in enumerate([5, 20]):
            xs, ys, yl, yh = [], [], [], []
            for j, m in enumerate(models):
                row = va[(va.model == m) & (va.h == h)]
                if row.empty:
                    continue
                row = row.iloc[0]
                xs.append(j + (i - 0.5) * 0.3)
                ys.append(row.ic_pooled)
                yl.append(row.ic_pooled - row.ic_pooled_ci_lo)
                yh.append(row.ic_pooled_ci_hi - row.ic_pooled)
                rows.append({"asset": a, "model": m, "h": h, "n_rows": row.n_rows, "ic_mean": row.ic_mean,
                             "ic_pooled": row.ic_pooled, "ic_pooled_ci_lo": row.ic_pooled_ci_lo,
                             "ic_pooled_ci_hi": row.ic_pooled_ci_hi, "p_one_sided": row.p_one_sided,
                             "rmse": row.rmse, "h6_threshold": 0.30})
            if xs:
                ax.bar(xs, ys, width=0.26, color=HCOL[h if h == 5 else 20], label=f"h = {h}", zorder=2)
                ax.errorbar(xs, ys, yerr=[yl, yh], fmt="none", ecolor=PAL["ink2"], elinewidth=1, capsize=2, zorder=3)
        ax.axhline(0.30, color=PAL["orange"], lw=1, ls="--", label="H6 threshold 0.30")
        ax.axhline(0, color=PAL["gray"], lw=0.8)
        ax.set_xticks(range(len(models)))
        ax.set_xticklabels([names[m] for m in models], fontsize=8)
        ax.set_title(a, loc="left", fontsize=10, color=PAL["ink"])
        ax.set_ylabel("Rank IC (pooled, 95% block CI)", color=PAL["ink2"], fontsize=8)
    h, lab = axes[0][0].get_legend_handles_labels()
    if h:
        fig.legend(h, lab, loc="upper center", ncol=3, frameon=False, fontsize=8, bbox_to_anchor=(0.5, 1.0))
    fig.tight_layout(rect=(0, 0, 1, 0.9))
    write_figdata(pd.DataFrame(rows), datadir / "fig_vol_control.csv", cols)
    save_fig(fig, figdir / "fig_vol_control.png")


def fig_costs(run_dir: Path, figdir: Path, datadir: Path):
    st = load_csv(run_dir, "run_ml", "strategies.csv")
    cols = ["asset", "variant", "rank_2bp", "cost_bp", "sharpe", "dsr", "bh_sharpe", "series"]
    if st is None:
        write_figdata(None, datadir / "fig_costs.csv", cols)
        fig, ax = plt.subplots(figsize=(7, 4), facecolor=PAL["surface"])
        placeholder(ax, "Sharpe vs cost", "run_ml")
        save_fig(fig, figdir / "fig_costs.png")
        return
    st = st.copy()
    st["variant"] = st.task + ":" + st.model + ":h" + st.h.astype(str) + ":" + st.kind
    assets = list(dict.fromkeys(st.asset))
    fig, axes = plt.subplots(1, max(len(assets), 1), figsize=(5.4 * max(len(assets), 1), 4.4),
                             facecolor=PAL["surface"], squeeze=False)
    rows = []
    for ax, a in zip(axes[0], assets):
        sa = st[st.asset == a]
        style_axes(ax)
        base = sa[sa.cost_bp == 2.0].dropna(subset=["sharpe"]).sort_values("sharpe", ascending=False)
        top = base.head(3).variant.tolist()
        for k, v in enumerate(top):
            sv = sa[sa.variant == v].sort_values("cost_bp")
            ax.plot(sv.cost_bp, sv.sharpe, marker="o", ms=4, lw=1.4, color=CAT3[k], label=v)
            for _, r in sv.iterrows():
                rows.append({"asset": a, "variant": v, "rank_2bp": k + 1, "cost_bp": r.cost_bp, "sharpe": r.sharpe,
                             "dsr": r.dsr, "bh_sharpe": r.bh_sharpe, "series": v})
        bh = sa[sa.cost_bp.notna()].groupby("cost_bp").bh_sharpe.first().sort_index()
        if len(bh):
            ax.plot(bh.index, bh.values, color=PAL["ink2"], ls="--", lw=1.2, label="buy & hold")
            for c, s in bh.items():
                rows.append({"asset": a, "variant": "buy & hold", "rank_2bp": "", "cost_bp": c, "sharpe": s,
                             "dsr": "", "bh_sharpe": s, "series": "buy & hold"})
        ax.axhline(0, color=PAL["gray"], lw=0.8)
        ax.set_xlabel("Cost per side (bp)", color=PAL["ink2"], fontsize=8)
        ax.set_ylabel("Annualised Sharpe (daily)", color=PAL["ink2"], fontsize=8)
        ax.set_title(a, loc="left", fontsize=10, color=PAL["ink"])
        ax.set_xticks([0, 1, 2, 5, 10])
        ax.legend(frameon=False, fontsize=6.5, loc="best")
    fig.tight_layout()
    write_figdata(pd.DataFrame(rows), datadir / "fig_costs.csv", cols)
    save_fig(fig, figdir / "fig_costs.png")


def fig_dr_flips(run_dir: Path, figdir: Path, datadir: Path):
    dr = load_json(run_dir, "run_dr_struct")
    cols = ["asset", "definition", "n_without", "k_without", "rate_without", "n_with", "k_with", "rate_with", "ratio",
            "p_one_sided", "pass_def"]
    if dr is None:
        write_figdata(None, datadir / "fig_dr_flips.csv", cols)
        fig, ax = plt.subplots(figsize=(7, 4), facecolor=PAL["surface"])
        placeholder(ax, "DR flip true-rate", "run_dr_struct")
        save_fig(fig, figdir / "fig_dr_flips.png")
        return
    assets = list(dr["assets"].keys())
    fig, axes = plt.subplots(1, max(len(assets), 1), figsize=(4.6 * max(len(assets), 1), 4.4),
                             facecolor=PAL["surface"], squeeze=False)
    rows = []
    for ax, a in zip(axes[0], assets):
        d = dr["assets"][a]["flip"]
        style_axes(ax)
        xs = np.arange(2)
        for k, defn in enumerate(["a", "b"]):
            e = d[defn]
            rows.append({"asset": a, "definition": defn, "n_without": e["n_without"], "k_without": e["k_without"],
                         "rate_without": e["rate_without"], "n_with": e["n_with"], "k_with": e["k_with"],
                         "rate_with": e["rate_with"], "ratio": e["ratio"], "p_one_sided": e["p_one_sided"],
                         "pass_def": e["pass"]})
        wo = [r["rate_without"] for r in rows if r["asset"] == a]
        wi = [r["rate_with"] for r in rows if r["asset"] == a]
        ax.bar(xs - 0.18, wo, width=0.34, color=PAL["gray_light"], edgecolor=PAL["gray"], label="without displacement")
        ax.bar(xs + 0.18, wi, width=0.34, color=PAL["blue"], label="with displacement")
        for x, rr in zip(xs, [r for r in rows if r["asset"] == a]):
            ax.text(x, max(rr["rate_with"] or 0, rr["rate_without"] or 0) + 0.02,
                    f"ratio {fnum(rr['ratio'], 2)}\np {fnum(rr['p_one_sided'], 3)}\n"
                    f"n {rr['n_with']}/{rr['n_without']}", ha="center", fontsize=6.5, color=PAL["ink2"])
        ax.set_xticks(xs)
        ax.set_xticklabels(["definition (a)\nas written", "definition (b)\ncausal"], fontsize=8)
        ax.set_ylim(0, 1.05)
        ax.set_ylabel("True-rate of flips", color=PAL["ink2"], fontsize=8)
        ax.set_title(a, loc="left", fontsize=10, color=PAL["ink"])
    h, lab = axes[0][0].get_legend_handles_labels()
    if h:
        fig.legend(h, lab, loc="upper center", ncol=2, frameon=False, fontsize=8, bbox_to_anchor=(0.5, 1.0))
    fig.tight_layout(rect=(0, 0, 1, 0.9))
    write_figdata(pd.DataFrame(rows), datadir / "fig_dr_flips.csv", cols)
    save_fig(fig, figdir / "fig_dr_flips.png")


BUG_METRIC = {
    "I1": ("rank IC, h=5 (mean of yearly)", "clean", "ic_mean", "buggy", "ic_mean", 0.0),
    "I2": ("rank IC, h=5 (mean of yearly)", "clean", "ic_mean", "buggy", "ic_mean", 0.0),
    "I3": ("rank IC, h=5 (mean of yearly)", "clean", "ic_mean", "buggy", "ic_mean", 0.0),
    "I4": ("rank IC, h=5 (mean of yearly)", "clean", "ic_mean", "buggy", "ic_mean", 0.0),
    "I5": ("rank IC, h=5 (mean of yearly)", "clean", "ic_mean", "buggy", "ic_mean", 0.0),
    "I6": ("barrier win rate", "clean", "win_rate", "buggy", "win_rate", None),
    "I7": ("DSR of excess P&L", "clean", "dsr_excess", "selected", "dsr_excess", 0.95),
    "I8": ("annualised Sharpe", "clean", "sharpe_ann", "buggy", "sharpe_reported", None),
}


def fig_bugs(run_dir: Path, figdir: Path, datadir: Path, holds: dict):
    bg = load_csv(run_dir, "run_bugs", "bugs.csv")
    cols = ["bug", "metric", "asset", "clean", "buggy", "reference_line", "h7_holds"]
    if bg is None:
        write_figdata(None, datadir / "fig_bugs.csv", cols)
        fig, ax = plt.subplots(figsize=(7, 4), facecolor=PAL["surface"])
        placeholder(ax, "Clean vs buggy headline metric", "run_bugs")
        save_fig(fig, figdir / "fig_bugs.png")
        return
    rows = []
    fig, axes = plt.subplots(2, 4, figsize=(15, 7.2), facecolor=PAL["surface"])
    for ax, (bug, (metric, cv, cc, bv, bc, ref)) in zip(axes.ravel(), BUG_METRIC.items()):
        style_axes(ax)
        assets = list(dict.fromkeys(bg[bg.bug == bug].asset))
        xs = np.arange(len(assets))
        cvals, bvals = [], []
        for a in assets:
            sub = bg[(bg.bug == bug) & (bg.asset == a)]
            c = sub[sub.version == cv][cc]
            b = sub[sub.version == bv][bc]
            cv_ = float(c.iloc[0]) if len(c) and pd.notna(c.iloc[0]) else float("nan")
            bv_ = float(b.iloc[0]) if len(b) and pd.notna(b.iloc[0]) else float("nan")
            cvals.append(cv_)
            bvals.append(bv_)
            rows.append({"bug": bug, "metric": metric, "asset": a, "clean": cv_, "buggy": bv_,
                         "reference_line": ref if ref is not None else "",
                         "h7_holds": holds.get(bug, "")})
        if assets:
            ax.bar(xs - 0.18, cvals, width=0.34, color=PAL["gray"], label="clean")
            ax.bar(xs + 0.18, bvals, width=0.34, color=PAL["orange"], label="buggy / selected")
        if ref is not None:
            ax.axhline(ref, color=PAL["ink2"], ls="--", lw=1, label=f"reference {ref}")
        ax.axhline(0, color=PAL["gray"], lw=0.7)
        ax.set_xticks(xs)
        ax.set_xticklabels(assets, fontsize=8)
        ax.set_title(f"{bug}: {metric}", loc="left", fontsize=9, color=PAL["ink"])
        ax.set_ylabel(metric, color=PAL["ink2"], fontsize=7)
        if holds.get(bug) is not None and holds.get(bug) != "":
            ax.set_title(f"{bug}: {metric}  (H7 holds: {fnum(holds[bug])})", loc="left", fontsize=8.5,
                         color=PAL["ink"])
    h, lab = axes[0][0].get_legend_handles_labels()
    if h:
        fig.legend(h, lab, loc="upper center", ncol=3, frameon=False, fontsize=8, bbox_to_anchor=(0.5, 1.0))
    fig.tight_layout(rect=(0, 0, 1, 0.93))
    write_figdata(pd.DataFrame(rows), datadir / "fig_bugs.csv", cols)
    save_fig(fig, figdir / "fig_bugs.png")


def fig_deal_lab(run_dir: Path, figdir: Path, datadir: Path):
    dl = load_json(run_dir, "run_deal_lab")
    cols = ["asset", "arm", "status", "verdict", "n_cells", "n_pass", "n_ok_not_pass", "n_insufficient", "n_no_folds",
            "n_not_measured"]
    if dl is None:
        write_figdata(None, datadir / "fig_deal_lab.csv", cols)
        fig, ax = plt.subplots(figsize=(7, 4), facecolor=PAL["surface"])
        placeholder(ax, "deal_lab cell summary", "run_deal_lab")
        save_fig(fig, figdir / "fig_deal_lab.png")
        return
    rows = []
    for a, arms in dl["assets"].items():
        for arm, info in arms.items():
            row = {"asset": a, "arm": arm, "status": info.get("status"), "verdict": info.get("verdict") or "",
                   "n_cells": 20, "n_pass": 0, "n_ok_not_pass": 0, "n_insufficient": 0, "n_no_folds": 20,
                   "n_not_measured": 20}
            csv = info.get("cells_csv")
            if csv and (run_dir / "run_deal_lab" / csv).exists():
                c = pd.read_csv(run_dir / "run_deal_lab" / csv)
                row["n_cells"] = len(c)
                row["n_pass"] = int((c["pass"] == True).sum())  # noqa: E712
                row["n_ok_not_pass"] = int(((c["status"] == "OK") & (c["pass"] != True)).sum())  # noqa: E712
                row["n_insufficient"] = int((c["status"] == "INSUFFICIENT").sum())
                row["n_no_folds"] = int((c["status"] == "NO_FOLDS").sum())
                row["n_not_measured"] = row["n_insufficient"] + row["n_no_folds"]
            rows.append(row)
    labels = [f"{r['asset']} {r['arm']}" for r in rows]
    fig, ax = plt.subplots(figsize=(9, 0.5 * max(len(rows), 1) + 1.8), facecolor=PAL["surface"])
    style_axes(ax)
    ax.yaxis.grid(False)
    ax.xaxis.grid(True, color=PAL["grid"], linewidth=0.7)
    y = np.arange(len(rows))
    left = np.zeros(len(rows))
    parts = [("n_pass", "pass (deal_lab rule)", PAL["blue"], None),
             ("n_ok_not_pass", "measured, not pass", PAL["blue_light"], None),
             ("n_insufficient", "INSUFFICIENT (not measured)", PAL["gray_light"], None),
             ("n_no_folds", "NO_FOLDS (not measured)", "#ffffff", "//")]
    if rows:
        for key, lab, col, hatch in parts:
            vals = np.array([r[key] for r in rows], float)
            ax.barh(y, vals, left=left, color=col, edgecolor=PAL["gray"], hatch=hatch, label=lab, height=0.6)
            left += vals
        for i, r in enumerate(rows):
            ax.text(21, i, f"{r['status']}; {r['verdict'] or 'no verdict'}", va="center", fontsize=7.5,
                    color=PAL["ink2"])
    ax.set_yticks(y)
    ax.set_yticklabels(labels, fontsize=8)
    ax.invert_yaxis()
    ax.set_xlim(0, 36)
    ax.set_xticks([0, 5, 10, 15, 20])
    ax.set_xlabel("cells (of 20 default deal_lab cells)", color=PAL["ink2"], fontsize=8)
    ax.set_title("deal_lab 1.1: cell status per asset and arm", loc="left", fontsize=10, color=PAL["ink"])
    ax.legend(frameon=False, fontsize=7, loc="lower center", bbox_to_anchor=(0.4, -0.42), ncol=2)
    fig.tight_layout()
    write_figdata(pd.DataFrame(rows), datadir / "fig_deal_lab.csv", cols)
    save_fig(fig, figdir / "fig_deal_lab.png")


# ----------------------------------------------------------------------------- hypotheses

def na(hid: str, why: str) -> dict:
    return {"id": hid, "result": why, "verdict": "NOT RUN"}


def h1(fl, prim):
    if fl is None:
        return na("H1", "feature_lab not run")
    if prim is None or len(prim) < 2:
        return na("H1", "fewer than two primary assets")
    feats = None
    per_asset = []
    for a in prim:
        p = pass_set(fl, a, "A", "5") | pass_set(fl, a, "A", "20")
        per_asset.append(f"{a}: PASS/PASS(weak) at h5 or h20 = {len(p)}")
        feats = p if feats is None else feats & p
    feats = sorted(feats or [])
    nonweak = fl.get("H1_violations") or []
    verdict = "NOT CONFIRMED" if feats else "CONFIRMED"
    res = "; ".join(per_asset) + f". Features passing on every primary asset: {feats or 'none'}" \
          f" (runner non-weak list: {nonweak or 'none'})"
    return {"id": "H1", "result": res, "verdict": verdict}


def h2(fl, dr_dl, prim):
    if fl is None:
        return na("H2", "feature_lab not run")
    if prim is None or len(prim) < 2:
        return na("H2", "fewer than two primary assets")
    names_b = set()
    for a in prim:
        for h in ("1", "5", "20"):
            names_b |= {f for f in pass_set(fl, a, "B", h)}
    names_a = set()
    for a in prim:
        for h in ("1", "5", "20"):
            names_a |= {f for f in pass_set(fl, a, "A", h) if f.startswith("dr_")}
    viol = []
    for f in sorted(names_a | names_b):
        ok = True
        for a in prim:
            hit = False
            for h in ("1", "5", "20"):
                if f in pass_set(fl, a, "A", h) or f in pass_set(fl, a, "B", h):
                    hit = True
            ok = ok and hit
        if ok:
            viol.append(f)
    feat_part = f"DR feature PASS/PASS(weak) on every primary asset: {viol or 'none'}"
    if dr_dl is None:
        return {"id": "H2", "result": feat_part + "; deal_lab not run", "verdict": "NOT RUN"}
    reading = dr_dl.get("H2_reading")
    cells_part = f"deal_lab DR cells passing: {dr_dl.get('H2_dr_cells_pass')} (reading {reading}; measured DR cells " \
                 f"{dr_dl.get('H2_dr_cells_measured_by_asset')})"
    if viol or reading == "FALSIFIED":
        verdict = "NOT CONFIRMED"
    elif reading == "NOT_FALSIFIED":
        verdict = "CONFIRMED"
    else:
        verdict = "NOT RUN"
    return {"id": "H2", "result": feat_part + "; " + cells_part, "verdict": verdict}


def h3(dr):
    if dr is None:
        return na("H3", "dr_struct not run")
    if dr.get("H3_pass_a") is None:
        return na("H3", "no assets")
    parts = []
    for a, info in dr["assets"].items():
        fa = info["flip"]["a"]
        fb = info["flip"]["b"]
        parts.append(f"{a}: (a) n {fa['n_with']}/{fa['n_without']}, rate {fnum(fa['rate_with'])} vs "
                     f"{fnum(fa['rate_without'])}, ratio {fnum(fa['ratio'], 2)}, p {fnum(fa['p_one_sided'])}; "
                     f"(b) ratio {fnum(fb['ratio'], 2)}, p {fnum(fb['p_one_sided'])}")
    verdict = "CONFIRMED" if dr["H3_pass_a"] else "NOT CONFIRMED"
    return {"id": "H3", "result": "; ".join(parts) + f". H3 (a) pass by asset: {dr['H3_pass_a_by_asset']}; "
                                 f"(b) pass by asset: {dr['H3_pass_b_by_asset']}", "verdict": verdict}


def h45(ml):
    if ml is None:
        return na("H4", "run_ml not run"), na("H5", "run_ml not run")
    h4 = ml["H4"]
    h5 = ml["H5"]
    r4 = (f"BH-significant IC>0 items: {h4['ic_bh_significant']}; BH-significant DM gain vs M0: "
          f"{h4['dm_bh_significant']}; violations on every primary asset: {h4['violations'] or 'none'}")
    r5 = (f"buy&hold Sharpe (2 bp, reference): {({k: fnum(v) for k, v in h5['bh_sharpe'].items()})}; "
          f"DSR>0.95 at 2 bp: {h5['dsr_gt_095_2bp']}; violations on every primary asset: {h5['violations'] or 'none'}")
    return ({"id": "H4", "result": r4, "verdict": "CONFIRMED" if h4["pass"] else "NOT CONFIRMED"},
            {"id": "H5", "result": r5, "verdict": "CONFIRMED" if h5["pass"] else "NOT CONFIRMED"})


def h6(ml):
    if ml is None:
        return na("H6", "run_ml not run")
    h6 = ml["H6"]
    parts = []
    for a, v in h6["per_asset"].items():
        parts.append(f"{a}: HAR IC h5 {fnum(v['har_ic_h5'])}, h20 {fnum(v['har_ic_h20'])}; ridge h5 "
                     f"{fnum(v['ridge_ic_h5'])}, h20 {fnum(v['ridge_ic_h20'])}; |ridge-HAR| h5 "
                     f"{fnum(abs(v['diff_h5']))}, h20 {fnum(abs(v['diff_h20']))}; pass {v['pass']}")
    verdict = "CONFIRMED" if h6["pass"] else "VOID (H6)"
    return {"id": "H6", "result": "; ".join(parts), "verdict": verdict}


def h7(bg):
    if bg is None:
        return na("H7", "run_bugs not run"), {}
    h7d = bg["H7"]
    holds = {k: h7d[k].get("holds") for k in ("I1", "I2", "I3", "I4", "I5", "I6", "I7")}
    needed = ["I1", "I2", "I3", "I4", "I5", "I6", "I7"]
    if any(holds[k] is False for k in needed):
        verdict = "NOT CONFIRMED"
    elif any(holds[k] is None for k in needed):
        verdict = "NOT RUN"
    else:
        verdict = "CONFIRMED"
    parts = [f"{k}: {'holds' if holds[k] else ('does not hold' if holds[k] is False else 'untestable in dev')}"
             for k in needed]
    return {"id": "H7", "result": "; ".join(parts), "verdict": verdict}, holds


def h8(ml, ch):
    if ml is None:
        return na("H8", "run_ml not run")
    h8d = ml["H8"]
    if ch is None:
        return na("H8", "run_chronos not run")
    if h8d.get("pass") is None:
        return {"id": "H8", "result": h8d.get("note") or "no testable post-release rows", "verdict": "NOT RUN"}
    return {"id": "H8", "result": f"post-release BH-significant: {h8d['post_release_bh_significant'] or 'none'}; "
                                  f"testable: {h8d['testable_post_release']}", "verdict": "CONFIRMED" if h8d["pass"]
            else "NOT CONFIRMED"}


def h9(dl, prim):
    if dl is None:
        return na("H9", "deal_lab not run")
    h9d = dl.get("H9", {})
    if prim is None or any(a not in h9d for a in prim):
        missing = [a for a in (prim or []) if a not in h9d]
        return {"id": "H9", "result": f"no H9 rows for {missing}", "verdict": "NOT RUN"}
    parts = [f"{a}: sign + {v['cells_sign_positive']} / - {v['cells_sign_negative']}, BH-sig + "
             f"{v['cells_positive_bh_significant']}, median diff {fnum(v['median_diff'])}" for a, v in h9d.items()]
    pos = all(v["cells_sign_positive"] > v["cells_sign_negative"] for a, v in h9d.items() if a in prim)
    return {"id": "H9", "result": "; ".join(parts), "verdict": "CONFIRMED" if pos else "NOT CONFIRMED"}


# ----------------------------------------------------------------------------- report

def build(run: str, out: Path | None = None) -> Path:
    run_dir = ROOT / "bench" / "results" / run
    figdir = run_dir / "figures"
    datadir = run_dir / "figdata"
    figdir.mkdir(parents=True, exist_ok=True)
    datadir.mkdir(parents=True, exist_ok=True)

    fl = load_json(run_dir, "run_feature_lab")
    dr = load_json(run_dir, "run_dr_struct")
    dl = load_json(run_dir, "run_deal_lab")
    ml = load_json(run_dir, "run_ml")
    ch = load_json(run_dir, "run_chronos")
    bg = load_json(run_dir, "run_bugs")
    prim_candidates = []
    for src in (fl, dl, ml, bg):
        if src and src.get("primary_assets"):
            prim_candidates = src["primary_assets"]
            break
    if ml and ml.get("primary"):
        prim_candidates = ml["primary"]
    prim = prim_candidates or None

    # figures first (H7 holds are needed for the bug figure)
    _, holds = h7(bg)
    fig_ladder(run_dir, figdir, datadir)
    fig_vol_control(run_dir, figdir, datadir)
    fig_costs(run_dir, figdir, datadir)
    fig_dr_flips(run_dir, figdir, datadir)
    fig_bugs(run_dir, figdir, datadir, holds)
    fig_deal_lab(run_dir, figdir, datadir)

    results = [h1(fl, prim), h2(fl, dl, prim), h3(dr)]
    h4r, h5r = h45(ml)
    results += [h4r, h5r, h6(ml)]
    h7r, _ = h7(bg)
    results += [h7r, h8(ml, ch), h9(dl, prim)]
    results.sort(key=lambda r: int(r["id"][1:]))

    prot = protocol_rows()
    head, dirty = git_info()
    h6_res = next(r for r in results if r["id"] == "H6")
    void = h6_res["verdict"] == "VOID (H6)"

    L = []
    L.append(f"# Benchmark report: run `{run}`\n")
    if void:
        L.append("> **RESULTS VOID UNTIL THE PIPELINE IS FIXED.** The positive control H6 (volatility predictability) "
                 "failed on at least one asset (see H6 below). Per PROTOCOL section 7 no other result in this report "
                 "is interpretable until the pipeline bug is found.\n")
    elif h6_res["verdict"] == "NOT RUN":
        L.append("> **Positive control H6 not evaluated.** Results are not interpretable as a benchmark until it is.\n")
    L.append(f"- Generated: {datetime.now().isoformat(timespec='seconds')}")
    L.append(f"- Git commit (HEAD): `{head}`")
    if dirty is None:
        L.append("- Working tree: git status unavailable")
    else:
        L.append(f"- Working tree under bench/: {len(dirty)} changed or untracked path(s) at report time "
                 "(results are not committed; see `git status`)")
    L.append(f"- Run name: `{run}` (dev = development fixture + synthetic; not the pre-registered run1)")
    L.append(f"- Protocol: bench/PROTOCOL.md (v1, frozen); primary assets: {prim or 'none'}\n")

    L.append("## Hypotheses\n")
    L.append("Prediction and decision rule are copied from PROTOCOL section 7. Verdicts: CONFIRMED / NOT CONFIRMED "
             "(prediction held / failed), VOID (H6) (positive control failed, benchmark void), NOT RUN (no output).\n")
    hrows = []
    for r in results:
        pred, rule = prot.get(r["id"], ("", ""))
        hrows.append({"id": r["id"], "prediction": pred, "decision rule": rule, "result": r["result"],
                      "verdict": r["verdict"]})
    L.append(md_table(hrows, ["id", "prediction", "decision rule", "result", "verdict"]))

    L.append("## Data snapshot (bench/SNAPSHOT.json)\n")
    snap = json.loads((ROOT / "bench" / "SNAPSHOT.json").read_text(encoding="utf-8"))
    srows = []
    for k, v in snap.get("files", {}).items():
        srows.append({"file": k, "symbol": v.get("symbol"), "rows": v.get("rows"), "first": v.get("first"),
                      "last": v.get("last"), "sha256_csv": v.get("sha256_csv")})
    L.append(f"Source: {snap.get('source')}; end {snap.get('end')}; fetched {snap.get('fetched_utc')}. "
             "Hashes are of the CSV snapshot used by the run (DEVIATIONS D3).\n")
    L.append(md_table(srows, ["file", "symbol", "rows", "first", "last", "sha256_csv"]))

    L.append("## Deviations (bench/DEVIATIONS.md)\n")
    L.append(md_table(deviations(), ["id", "date", "change", "reason"]))

    L.append("## Runners\n")
    rrows = []
    for rn in RUNNERS:
        s = load_json(run_dir, rn)
        rt = s.get("runtime_s") if s else None
        if rt is None and s:
            rt = s.get("total_runtime_s")
        rrows.append({"runner": rn, "status": "done" if s else "NOT RUN",
                      "runtime_s (dev)": rt if rt is not None else "–"})
    L.append(md_table(rrows, ["runner", "status", "runtime_s (dev)"]))
    L.append("Chronos-2 runs in the ALGOTRADING_NEW venv (see run_chronos docstring); its runtime is the wall time "
             "reported in its summary.\n")

    L.append("## Figures\n")
    for f in FIGS:
        L.append(f"- `figures/{f}.png` with `figdata/{f}.csv`")
    L.append("")
    L.append("Note on the palette: the categorical slots 1-3 are the validated light-surface slots of the dataviz "
             "reference palette; the all-pairs validator script could not run here (node not installed), so the "
             "validation cited is the documented one, not a fresh run.\n")

    # --- feature_lab
    L.append("## feature_lab (H1, H2)\n")
    if fl is None:
        L.append("NOT RUN.\n")
    else:
        crow = []
        for a, bd in fl["counts"].items():
            for b, hd in bd.items():
                for h, c in hd.items():
                    crow.append({"asset": a, "batch": b, "h": h, **c})
        L.append("Verdict counts per asset, batch (A = F1, B = DR) and horizon (PASS counts non-weak only; "
                 "PASS(weak) per DEVIATIONS D5):\n")
        L.append(md_table(crow, ["asset", "batch", "h", "PASS", "PASS(weak)", "WARN", "FAIL"]))
        vp = load_csv(run_dir, "run_feature_lab", "verdicts.csv")
        if vp is not None and not vp.empty:
            top = []
            for a in vp.asset.unique():
                sub = vp[(vp.asset == a) & (vp.horizon == 5) & (vp.batch == "A")].copy()
                sub = sub.sort_values("ic", key=lambda s: -s.abs()).head(5)
                for _, r in sub.iterrows():
                    top.append({"asset": a, "feature": r.feature, "ic (h5)": r.ic, "p_exact": r.p_exact,
                                "label": r.label})
            L.append("Five F1 features with the largest |IC| at h = 5 per asset (verdicts.csv):\n")
            L.append(md_table(top, ["asset", "feature", "ic (h5)", "p_exact", "label"]))
        L.append(f"Integrity: p-value recompute mismatches {fl.get('pvalue_recompute_mismatches')}; FDR reason "
                 f"mismatches {fl.get('fdr_reason_mismatches')} (checked {fl.get('fdr_reason_checked')}). "
                 f"Skipped feature files: {sum(len(v) for v in fl.get('skipped_features', {}).values())}. "
                 f"Settings: {fl.get('settings')}. Runtime {fl.get('runtime_s')} s.\n")

    # --- DR structure
    L.append("## DR structure (H3)\n")
    if dr is None:
        L.append("NOT RUN.\n")
    else:
        drows = []
        for a, info in dr["assets"].items():
            for kind in ("flip", "market_shift"):
                for d in ("a", "b"):
                    e = info[kind][d]
                    drows.append({"asset": a, "kind": kind, "def": d, "n_with": e["n_with"], "rate_with": e["rate_with"],
                                  "n_without": e["n_without"], "rate_without": e["rate_without"],
                                  "ratio": e["ratio"], "p_one_sided": e["p_one_sided"],
                                  "p_fisher": e["p_fisher_one_sided"], "pass": e.get("pass", "–")})
        L.append(md_table(drows, ["asset", "kind", "def", "n_with", "rate_with", "n_without", "rate_without", "ratio",
                                  "p_one_sided", "p_fisher", "pass"]))
        L.append(f"Confirmed share (next DR event is a same-direction market shift, descriptive): " +
                 "; ".join(f"{a}: flips {fnum(i['flip_confirmed_share'])}" for a, i in dr["assets"].items()) + ".\n")
        L.append(f"H3 flip BH family reject (descriptive): (a) {dr.get('H3_pass_a_bh_family')}, "
                 f"(b) {dr.get('H3_pass_b_bh_family')}. Note: {dr.get('note')}\n")
        L.append("Definition (a) = engine had_displacement (uses bar i+1, DEVIATIONS D4); (b) = causal dr_last_disp. "
                 "a_only (displacement under (a) but not (b)) is in summary.json and h3.csv.\n")

    # --- deal_lab
    L.append("## deal_lab (H2 DR part, H9)\n")
    if dl is None:
        L.append("NOT RUN.\n")
    else:
        arows = []
        for a, arms in dl["assets"].items():
            for arm, i in arms.items():
                arows.append({"asset": a, "arm": arm, "status": i["status"], "verdict": i.get("verdict") or "–",
                              "folds": i["folds"], "first_test_ts": i.get("first_test_ts") or "–",
                              "cells_ok": i.get("cells_ok") if i.get("cells_ok") is not None else "–",
                              "cells_passing": i.get("cells_passing") if i.get("cells_passing") is not None else "–",
                              "weeks_research": i["weeks_research"]})
        L.append(md_table(arows, ["asset", "arm", "status", "verdict", "folds", "first_test_ts", "cells_ok",
                                  "cells_passing", "weeks_research"]))
        L.append(f"H2 reading: **{dl.get('H2_reading')}**. H9 table:\n")
        hrows2 = [{"asset": a, **{k: v for k, v in x.items() if k != "reading"}, "reading": x.get("reading")}
                  for a, x in dl.get("H9", {}).items()]
        L.append(md_table(hrows2, ["asset", "n_cells", "cells_sign_positive", "cells_sign_negative",
                                   "cells_positive_bh_significant", "cells_negative_bh_significant", "median_diff",
                                   "reading"]))
        L.append("Not run: " + "; ".join(f"{a} {arm} ({why})" for a, arm, why in dl.get("not_run", [])) + ".\n")
        L.append("Library issues recorded in summary.json (settings.library_issues): deal_lab sub_per_entry = 7 for "
                 "weekly-on-daily, verdict cannot be PASS with one dataset, GSPC62 open unreliable, alignment tie.\n")

    # --- ML
    L.append("## ML ladder (H4, H5, H6, H8)\n")
    if ml is None:
        L.append("NOT RUN.\n")
    else:
        ic = load_csv(run_dir, "run_ml", "ic.csv")
        if ic is not None:
            irows = ic[(ic.task == "return") & (ic.period == "all")][
                ["asset", "model", "h", "n_rows", "coverage", "ic_mean", "ic_pooled", "ic_pooled_ci_lo",
                 "ic_pooled_ci_hi", "p_one_sided", "bh_sig_ic"]].to_dict("records")
            L.append("Return rank IC (test rows; the full table is `run_ml/ic.csv`):\n")
            L.append(md_table(irows, ["asset", "model", "h", "n_rows", "coverage", "ic_mean", "ic_pooled",
                                      "ic_pooled_ci_lo", "ic_pooled_ci_hi", "p_one_sided", "bh_sig_ic"]))
        cl = load_csv(run_dir, "run_ml", "classif.csv")
        if cl is not None:
            L.append("Sign classification vs M0 (log-loss gain > 0 is a gain; DM HAC):\n")
            L.append(md_table(cl.to_dict("records"), ["asset", "model", "h", "logloss", "mean_logloss_gain",
                                                      "dm_p_one_sided", "bh_sig_dm"]))
        st = load_csv(run_dir, "run_ml", "strategies.csv")
        if st is not None:
            srows2 = []
            for a in st.asset.unique():
                sub = st[(st.asset == a) & (st.cost_bp == 2.0)].dropna(subset=["sharpe"])
                for _, r in sub.sort_values("sharpe", ascending=False).head(5).iterrows():
                    srows2.append({"asset": a, "variant": f"{r.task}:{r.model}:h{r.h}:{r.kind}", "sharpe (2 bp)": r.sharpe,
                                   "excess_sharpe": r.excess_sharpe, "dsr": r.dsr, "bh_sharpe": r.bh_sharpe,
                                   "n_variants": r.n_variants})
            L.append("Top five strategies at 2 bp per asset (by Sharpe; all variants and costs in `run_ml/strategies.csv`):\n")
            L.append(md_table(srows2, ["asset", "variant", "sharpe (2 bp)", "excess_sharpe", "dsr", "bh_sharpe",
                                       "n_variants"]))
        vo = load_csv(run_dir, "run_ml", "vol.csv")
        if vo is not None:
            L.append("Volatility rank IC (positive control, T2):\n")
            L.append(md_table(vo.to_dict("records"), ["asset", "model", "h", "n_rows", "ic_mean", "ic_pooled",
                                                      "ic_pooled_ci_lo", "ic_pooled_ci_hi", "p_one_sided", "rmse"]))
        L.append("Causality (truncation mismatches; 0 = pass): " +
                 "; ".join(f"{a}: " + ", ".join(f"{k} {v}" for k, v in c.items() if k != "checked_cuts")
                           for a, c in ml["causality"].items()) + ".\n")
        L.append("H4 items BH-significant (per asset): IC " + str(ml["H4"]["ic_bh_significant"]) + "; DM " +
                 str(ml["H4"]["dm_bh_significant"]) + ".\n")
        L.append("H6 per asset: " + "; ".join(
            f"{a} pass={v['pass']}" for a, v in ml["H6"]["per_asset"].items()) +
                 f" -> benchmark_void = {ml['H6']['benchmark_void']}.\n")
        L.append(f"Test rows per asset: {ml.get('n_test_rows')}; splits {ml.get('n_splits')}; variants "
                 f"{ml.get('n_variants')}; runtime {ml.get('total_runtime_s')} s.\n")

    # --- Chronos
    L.append("## Chronos-2 (H8)\n")
    if ch is None:
        L.append("NOT RUN.\n")
    else:
        L.append(f"Model {ch.get('model_id')} (chronos {ch.get('chronos_version')}) on {ch.get('device')}; rows "
                 f"{ch.get('rows')}; sec per test row {ch.get('sec_per_test_row')}; GPU peak {ch.get('gpu_peak_mb')} "
                 f"MiB (limit {ch.get('gpu_limit_mb')}, ok {ch.get('gpu_limit_ok')}). Release date "
                 f"{ch.get('release_date')}: rows before it are possibly contaminated (PROTOCOL section 5).\n")
        arows2 = [{"asset": a, **{k: v for k, v in x.items() if k in ("first_test_year", "test_rows", "scored_rows",
                                                                    "post_release_dates", "selfcheck_max_abs_diff")}}
                  for a, x in ch["assets"].items()]
        L.append(md_table(arows2, ["asset", "first_test_year", "test_rows", "scored_rows", "post_release_dates",
                                   "selfcheck_max_abs_diff"]))
        if ml is not None:
            L.append(f"H8 status: {ml['H8'].get('note') or 'evaluated'}; pass = {ml['H8'].get('pass')}.\n")

    # --- bugs
    L.append("## Bug injection (H7)\n")
    if bg is None:
        L.append("NOT RUN.\n")
    else:
        bgcsv = load_csv(run_dir, "run_bugs", "bugs.csv")
        frows = []
        for bug in BUG_METRIC:
            for a in bg["primary_assets"]:
                sub = bgcsv[(bgcsv.bug == bug) & (bgcsv.asset == a)] if bgcsv is not None else pd.DataFrame()
                metric, cv, cc, bv, bc, ref = BUG_METRIC[bug]
                c = sub[sub.version == cv][cc]
                b = sub[sub.version == bv][bc]
                frows.append({"bug": bug, "asset": a, "headline": metric,
                              "clean": c.iloc[0] if len(c) else "–", "buggy": b.iloc[0] if len(b) else "–",
                              "H7 holds": h7d_holds(bg, bug, a)})
        L.append(md_table(frows, ["bug", "asset", "headline", "clean", "buggy", "H7 holds"]))
        L.append("I7 detail (selected variant, per asset): " + "; ".join(
            f"{a}: {v['best']} reported Sharpe {fnum(v['reported_sharpe'])}, DSR excess {fnum(v['dsr'])}"
            for a, v in bg["H7"]["I7"]["per_asset"].items()) + ".\n")
        L.append(f"Scanner hits on injected code: {bg.get('scanner_hits')}. I4 is untestable in dev (non-directional "
                 "stand-in); I8 is a reporting check and has no H7 verdict.\n")

    out = out or (run_dir / "REPORT.md")
    out.write_text("\n".join(L), encoding="utf-8")
    return out


def h7d_holds(bg: dict, bug: str, asset: str) -> str:
    """Per-asset H7 detail text for the bug table (holds flag for the whole bug, or per-asset decision where stored)."""
    item = bg["H7"].get(bug, {})
    pa = item.get("per_asset", {}).get(asset, {})
    if bug in ("I1", "I2", "I3", "I4", "I5"):
        return f"bh_sig={pa.get('significant_by_bh', pa.get('bh_sig', '–'))}, bug holds overall={item.get('holds')}"
    if bug == "I6":
        return f"win-rate up={pa.get('win_rate_buggy', 0) > pa.get('win_rate_clean', 1)}; overall={item.get('holds')}"
    if bug == "I7":
        return f"DSR>0.95={pa.get('dsr', 0) > 0.95}; overall={item.get('holds')}"
    return f"overall={item.get('holds')}"


def main(argv=None):
    ap = argparse.ArgumentParser(description="Build REPORT.md and figures from the runners' outputs.")
    ap.add_argument("--run", default="dev", choices=["dev", "run1"])
    args = ap.parse_args(argv)
    out = build(args.run)
    print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
