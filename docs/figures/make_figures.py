"""Figures for the README and docs. Written 2026-11-26; moved to docs/figures/ and extended 2026-12-04.

Reads only figure data that the frozen run1 code already wrote; computes nothing new on market data:
  bench/results/run1/figdata/fig_bugs.csv, fig_dr_flips.csv
the causal-flag intervals of post-hoc check P1, bench/results/run1/posthoc/p1_h3_ratio_ci.csv,
and generalize/results/verdicts_small_vs_full.csv (the café example), plus
docs/figures/data/commit_history_weekly.csv (weekly commit counts of the private history, aggregate only).
Writes docs/figures/price_of_errors.png, dr_flips.png, cafe_rule.png and commit_history.png.

    python docs/figures/make_figures.py
"""
from __future__ import annotations

from pathlib import Path

import matplotlib
import matplotlib.dates

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import pandas as pd  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
RUN1 = ROOT / "bench" / "results" / "run1"
FIG = RUN1 / "figdata"
OUT = Path(__file__).resolve().parent

INK = "#1f2328"
MUTED = "#8a8f98"
ACCENT = "#d9572b"
GOOD = "#2f6f9f"
GRID = "#e6e8eb"

plt.rcParams.update({
    "font.size": 10.5, "axes.edgecolor": MUTED, "axes.labelcolor": INK, "xtick.color": INK, "ytick.color": INK,
    "axes.spines.top": False, "axes.spines.right": False, "axes.grid": True, "grid.color": GRID,
    "grid.linewidth": 0.8, "axes.axisbelow": True, "savefig.facecolor": "white", "figure.facecolor": "white",
    "axes.titleweight": "bold", "axes.titlesize": 11.5, "axes.titlelocation": "left",
})


def save(fig, name: str) -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    fig.savefig(OUT / name, dpi=160, bbox_inches="tight")
    plt.close(fig)
    print("wrote", OUT / name)


def price_of_errors() -> None:
    d = pd.read_csv(FIG / "fig_bugs.csv")
    d = d[(d.asset == "SPY") & d.bug.isin(["I1", "I2", "I3", "I4", "I5"])].set_index("bug")
    labels = {"I1": "I1 dropna + positional join", "I2": "I2 next bar's data at close t",
              "I3": "I3 unfinished weekly bar", "I4": "I4 outside series one day late",
              "I5": "I5 scaler fitted on all rows"}
    order = ["I3", "I2", "I1", "I4", "I5"]
    fig, ax = plt.subplots(figsize=(7.2, 3.6))
    y = range(len(order))
    ax.barh([i + 0.2 for i in y], [d.loc[b, "clean"] for b in order], height=0.38, color=MUTED, label="clean pipeline")
    ax.barh([i - 0.2 for i in y], [d.loc[b, "buggy"] for b in order], height=0.38, color=ACCENT, label="same pipeline + one error")
    for i, b in enumerate(order):
        note = " (not significant)" if b == "I5" else ""
        ax.text(d.loc[b, "buggy"] + 0.006, i - 0.2, f"{d.loc[b, 'buggy']:.3f}{note}", va="center", fontsize=9.5, color=INK)
        ax.text(max(d.loc[b, "clean"], 0) + 0.006, i + 0.2, f"{d.loc[b, 'clean']:.3f}", va="center", fontsize=9.5, color=MUTED)
    ax.set_yticks(list(y), [labels[b] for b in order])
    ax.invert_yaxis()
    ax.set_xlabel("rank IC, 5-day horizon, SPY (mean of yearly ICs)")
    ax.set_xlim(0, 0.53)
    ax.grid(axis="y", visible=False)
    ax.set_title("One injected error can turn noise into a 'signal'")
    ax.legend(frameon=False, loc="lower right")
    save(fig, "price_of_errors.png")


def dr_flips() -> None:
    d = pd.read_csv(FIG / "fig_dr_flips.csv")
    assets = ["SPY", "QQQ", "GSPC62"]
    names = {"SPY": "SPY", "QQQ": "QQQ", "GSPC62": "^GSPC 1962-93"}
    a = d[d.definition == "a"].set_index("asset")
    b = d[d.definition == "b"].set_index("asset")
    # 95% intervals of the causal ratios (post-hoc P1, bootstrap over events); same counts as h3.csv.
    ci = pd.read_csv(RUN1 / "posthoc" / "p1_h3_ratio_ci.csv")
    ci = ci[(ci.kind == "flip") & (ci.definition == "b")].set_index("asset")
    fig, ax = plt.subplots(figsize=(7.2, 3.4))
    x = range(len(assets))
    ax.bar([i - 0.2 for i in x], [a.loc[s, "ratio"] for s in assets], width=0.38, color=ACCENT,
           label="flag that peeks up to two bars ahead")
    rb = [b.loc[s, "ratio"] for s in assets]
    lo = [ci.loc[s, "ratio_ci_lo"] for s in assets]
    hi = [ci.loc[s, "ratio_ci_hi"] for s in assets]
    ax.bar([i + 0.2 for i in x], rb, width=0.38, color=GOOD,
           label="causal flag (fixed before the run), 95% interval")
    ax.errorbar([i + 0.2 for i in x], rb, yerr=[[r - l for r, l in zip(rb, lo)], [h - r for r, h in zip(rb, hi)]],
                fmt="none", ecolor=INK, elinewidth=1, capsize=4)
    for i, s in enumerate(assets):
        ax.text(i - 0.2, a.loc[s, "ratio"] + 0.3, f"×{a.loc[s, 'ratio']:.1f}", ha="center", fontsize=9.5)
        ax.text(i + 0.2, hi[i] * 1.07, f"×{b.loc[s, 'ratio']:.2f}", ha="center", fontsize=9.5)
    ax.axhline(2, color=INK, lw=0.8, ls=":", label="pre-registered bar: ×2")
    ax.set_xticks(list(x), [names[s] for s in assets])
    ax.set_yscale("log")
    ax.set_yticks([1, 2, 5, 10, 20], ["1", "2", "5", "10", "20"])
    ax.set_ylabel("true-flip rate, with vs without\ndisplacement (ratio, log scale)")
    ax.grid(axis="x", visible=False)
    ax.set_title("The displacement effect was mostly look-ahead")
    ax.legend(frameon=False, loc="upper left", fontsize=9)
    save(fig, "dr_flips.png")


def cafe_rule() -> None:
    """The café question: one rule, judged after 60 days, one year and two years of daily data."""
    d = pd.read_csv(ROOT / "generalize" / "results" / "verdicts_small_vs_full.csv")
    d = d[d.dataset == "bike"].set_index("arm")
    arms = [("D1_first_60_days", "after 60 days"), ("D1_first_365_days", "after 1 year"),
            ("D1_warm_day", "after 2 years")]
    verdicts = {"INSUFFICIENT": "not enough data yet",
                "NOT DISTINGUISHABLE FROM ZERO": "not distinguishable\nfrom zero",
                "POSITIVE": "positive", "NEGATIVE": "negative"}
    fig, ax = plt.subplots(figsize=(7.6, 4.0))
    ticks = []
    for i, (arm, name) in enumerate(arms):
        r = d.loc[arm]
        ax.errorbar([i], [r["mean"]], yerr=[[r["mean"] - r.ci_lo], [r.ci_hi - r["mean"]]], fmt="o", ms=8,
                    color=GOOD, mec="white", mew=2, elinewidth=2, capsize=0, zorder=3)
        ax.text(i + 0.07, r["mean"], f"{r['mean']:+.0f}".replace("-", "\u2212"), va="center",
                fontsize=10, color=INK)
        ticks.append(f"{name}\nn = {int(r.n)} decisions\n{verdicts[r.verdict_word]}")
    ax.axhline(0, color=INK, lw=0.8)
    ax.set_xticks(range(len(arms)), ticks, fontsize=9.5, linespacing=1.35)
    ax.set_xlim(-0.5, len(arms) - 0.5)
    ax.set_ylabel("payoff per decision (made-up units)\n(2 \u00d7 extra customers \u2212 300 shift cost)")
    ax.grid(axis="x", visible=False)
    ax.set_title("Add a shift on warm days? Mean payoff with 95% interval")
    save(fig, "cafe_rule.png")


# Protocol freeze times (UTC) from docs/evidence.md, "Order of events".
FREEZES = [("2026-10-30T23:13:31", "run 1 rules\nfrozen 30 Oct", "right"),
           ("2026-11-13T22:26:55", "run 2 rules\nfrozen 13 Nov", "left")]


def commit_history() -> None:
    """Weekly commit counts of the private research history.

    Reads only docs/figures/data/commit_history_weekly.csv: one row per ISO week (Monday, UTC) with the number
    of commits on all branches. The CSV was computed from `git log --all` of the private repository and holds
    no messages, paths or authors.
    """
    d = pd.read_csv(OUT / "data" / "commit_history_weekly.csv", parse_dates=["week_start_utc"])
    total = int(d.commits.sum())
    fig, ax = plt.subplots(figsize=(7.6, 3.4))
    centre = d.week_start_utc + pd.Timedelta(days=3.5)
    ax.bar(centre, d.commits, width=4.5, color=GOOD, zorder=2)
    peak = d.loc[d.commits.idxmax()]
    ax.text(peak.week_start_utc + pd.Timedelta(days=3.5), peak.commits + 4, f"{int(peak.commits)}",
            ha="center", va="bottom", fontsize=9.5, color=INK)
    top = d.commits.max() * 1.18
    for when, label, side in FREEZES:
        t = pd.Timestamp(when)
        ax.axvline(t, color=INK, lw=0.8, ls=":", zorder=1)
        dx = pd.Timedelta(days=-1 if side == "right" else 1)
        ax.text(t + dx, top * 0.95, label, ha=side, va="top", fontsize=9, color=INK, linespacing=1.3)
    ax.set_ylim(0, top)
    ax.set_xlim(d.week_start_utc.min() - pd.Timedelta(days=2), d.week_start_utc.max() + pd.Timedelta(days=9))
    ax.xaxis.set_major_locator(matplotlib.dates.MonthLocator())
    ax.xaxis.set_major_formatter(matplotlib.dates.DateFormatter("%b %Y"))
    ax.set_ylabel("commits per week")
    ax.grid(axis="x", visible=False)
    ax.set_title(f"Private research history: {total} commits, 17 Jul to 1 Dec 2026")
    save(fig, "commit_history.png")


if __name__ == "__main__":
    price_of_errors()
    dr_flips()
    cafe_rule()
    commit_history()
