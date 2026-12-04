"""Draw the trading branch's figures from the committed sweep outputs.

Reads only CSV files that are in this repository (research/sweep/xlab/out/) and writes PNGs next to this script:

  search_winners_later.png   Sharpe ratio of the 102 portfolio systems in 2005-2017 (where the search looked)
                             against 2018-2021 and the 2022-2026 hold-out, with the ten best of 2005-2017 marked
  costs_shift.png            distribution of Sharpe ratios of the 9,328 sweep backtests before and after costs

    pip install pandas matplotlib
    python evidence/figures/make_figures.py          # prints the numbers each figure shows
"""
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

HERE = Path(__file__).resolve().parent
OUT = HERE.parents[1] / "research" / "sweep" / "xlab" / "out"

BLUE = "#257de0"        # the ten best of the design period
GRAY = "#8f8f8f"        # every other system
INK = "#191919"
INK2 = "#666666"
GRID = "#e6e6e6"

plt.rcParams.update({
    "font.size": 11, "axes.edgecolor": GRID, "axes.labelcolor": INK2, "xtick.color": INK2,
    "ytick.color": INK2, "axes.titlecolor": INK, "figure.facecolor": "white", "axes.facecolor": "white",
})


def search_winners_later() -> None:
    g = pd.read_csv(OUT / "gauntlet_d1.csv")
    top = g.nlargest(10, "sr_DESIGN")
    rest = g.drop(top.index)

    panels = [("sr_VALID", "2018–2021 (validation)"), ("sr_HOLDOUT", "2022–2026 (final hold-out)")]
    lo, hi = -1.6, 1.2
    fig, axes = plt.subplots(1, 2, figsize=(11, 5.4), sharex=True, sharey=True)
    for ax, (col, title) in zip(axes, panels):
        ax.axhline(0, color=GRID, lw=1, zorder=0)
        ax.axvline(0, color=GRID, lw=1, zorder=0)
        ax.plot([lo, hi], [lo, hi], ls=(0, (4, 3)), color=INK2, lw=1.2, zorder=1, label="same score as in 2005–2017")
        ax.scatter(rest["sr_DESIGN"], rest[col], s=22, color=GRAY, edgecolor="white", lw=0.8, zorder=2,
                   label="other 92 systems")
        ax.scatter(top["sr_DESIGN"], top[col], s=58, color=BLUE, edgecolor="white", lw=1.4, zorder=3,
                   label="10 best of 2005–2017")
        below = int((top[col] < top["sr_DESIGN"]).sum())
        count = "all 10" if below == 10 else f"{below} of the 10"
        ax.set_title(f"{title}\n{count} best scored lower than in 2005–2017", fontsize=11, loc="left")
        ax.set_xlim(lo, hi)
        ax.set_ylim(lo - 0.8, hi)
        ax.set_xlabel("Sharpe ratio, 2005–2017 (the period the search used)")
        ax.grid(False)
        for s in ("top", "right"):
            ax.spines[s].set_visible(False)
        print(f"{col}: top-10 range {top[col].min():.3f} .. {top[col].max():.3f}, "
              f"{(top[col] > 0).sum()} of 10 above zero, {below} of 10 below the diagonal; "
              f"all 102: Pearson r = {g['sr_DESIGN'].corr(g[col]):.2f}")
    axes[0].set_ylabel("Sharpe ratio in the later period")
    axes[0].legend(loc="lower right", frameon=False, fontsize=9)
    fig.suptitle("The best systems of 2005–2017 mostly scored lower in later years", x=0.06, ha="left",
                 fontsize=14, color=INK, fontweight="bold")
    fig.text(0.06, 0.01, "102 portfolio systems from the automated sweep, daily bars, trading costs included. "
             "Points below the dashed line did worse than in 2005–2017.\nSource: research/sweep/xlab/out/"
             "gauntlet_d1.csv. Drawn by evidence/figures/make_figures.py.", fontsize=8.5, color=INK2)
    fig.tight_layout(rect=(0, 0.06, 1, 0.95))
    fig.savefig(HERE / "search_winners_later.png", dpi=150)
    plt.close(fig)


def costs_shift() -> None:
    s = pd.read_csv(OUT / "sweep_design.csv")
    bins = np.arange(-3.0, 1.81, 0.1)
    fig, ax = plt.subplots(figsize=(9, 4.6))
    gross = s["sharpe_gross"].clip(bins[0], bins[-1])
    net = s["sharpe"].clip(bins[0], bins[-1])
    ax.hist(gross, bins=bins, histtype="step", lw=2, color=GRAY, label="before costs")
    ax.hist(net, bins=bins, color=BLUE, alpha=0.9, edgecolor="white", lw=0.6, label="after costs")
    ax.axvline(0, color=INK2, lw=1)
    n = len(s)
    pos_gross, pos_net = int((s["sharpe_gross"] > 0).sum()), int((s["sharpe"] > 0).sum())
    ax.set_title(f"{n:,} backtests: {pos_gross:,} made money before costs, {pos_net:,} after",
                 loc="left", fontsize=13, color=INK, fontweight="bold")
    ax.set_xlabel("Sharpe ratio, 2005–2017 (values beyond the axis are drawn at its edge)")
    ax.set_ylabel("number of backtests")
    for sp in ("top", "right"):
        ax.spines[sp].set_visible(False)
    ax.legend(frameon=False)
    fig.text(0.01, 0.01, "Source: research/sweep/xlab/out/sweep_design.csv (columns sharpe_gross and sharpe). "
             "Drawn by evidence/figures/make_figures.py.", fontsize=8.5, color=INK2)
    fig.tight_layout(rect=(0, 0.04, 1, 1))
    fig.savefig(HERE / "costs_shift.png", dpi=150)
    plt.close(fig)
    print(f"sweep: {n} backtests, {pos_gross} positive before costs, {pos_net} after, "
          f"median after costs {s['sharpe'].median():.3f}")


if __name__ == "__main__":
    search_winners_later()
    costs_shift()
