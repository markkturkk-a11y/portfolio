"""An example of drift-triggered refitting, using Decision Rehearsal Lab's synthetic fixture.

Python 3.11. Install numpy, pandas, matplotlib, scikit-learn>=1.4 and pyyaml.
    python replay.py
    python replay.py --config settings.yaml
    python replay.py --data synthetic_d1.csv --out results

This separate case-study example fits eight regressors once on the same initial
period. At the first sustained change in observed variance it fits a second
copy of each model. It compares both copies on the same subsequent dates.
The historical market benchmarks have their own annual training schedule.
"""
import argparse
from io import BytesIO
from pathlib import Path
from urllib.request import urlopen

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import yaml
from sklearn.base import clone
from sklearn.compose import TransformedTargetRegressor
from sklearn.ensemble import GradientBoostingRegressor, RandomForestRegressor
from sklearn.linear_model import LinearRegression, Ridge
from sklearn.metrics import root_mean_squared_error
from sklearn.neighbors import KNeighborsRegressor
from sklearn.neural_network import MLPRegressor
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler
from sklearn.svm import SVR
from sklearn.tree import DecisionTreeRegressor

SHA = "467a2640f2e21e7090fc6226613e775f729a59b5"
FIXTURE = f"https://raw.githubusercontent.com/markkturkk-a11y/portfolio/{SHA}/bench/tests/fixtures/synthetic_d1.csv"
DEFAULT = """
reference: 800
window: 40
ratio: 2.0
consecutive: 10
refit_rows: 252
horizon: 5
"""


def settings(path):
    cfg = yaml.safe_load(DEFAULT)
    if path:
        overrides = yaml.safe_load(path.read_text(encoding="utf-8"))
        if not isinstance(overrides, dict) or set(overrides) - set(cfg):
            raise ValueError(f"Expected YAML keys from {list(cfg)}")
        cfg.update(overrides)
    for name, value in cfg.items():
        valid_type = type(value) in (float, int) if name == "ratio" else type(value) is int
        if not valid_type or not np.isfinite(value) or value <= 0:
            raise ValueError(f"Invalid value for {name}")
    if cfg["window"] > cfg["reference"] or cfg["refit_rows"] < 20:
        raise ValueError("Check window, reference and refit_rows")
    return cfg


def regressors():
    # Cloning the entire pipeline refits each scaler from its own training rows.
    return {
        "HAR (OLS)": LinearRegression(),
        "Ridge": make_pipeline(StandardScaler(), Ridge(alpha=10)),
        "Nearest neighbors": make_pipeline(StandardScaler(), KNeighborsRegressor(20)),
        "Support vector": make_pipeline(StandardScaler(), SVR(C=1.0, kernel="rbf")),
        "Decision tree": DecisionTreeRegressor(max_depth=4, min_samples_leaf=10, random_state=0),
        "Random forest": RandomForestRegressor(n_estimators=100, min_samples_leaf=10, random_state=0),
        "Gradient boosting": GradientBoostingRegressor(n_estimators=100, max_depth=2, random_state=0),
        "Neural network": TransformedTargetRegressor(
            regressor=make_pipeline(StandardScaler(), MLPRegressor(
                hidden_layer_sizes=(8,), activation="tanh", solver="lbfgs",
                alpha=1.0, max_iter=2000, random_state=0)),
            transformer=StandardScaler()),
    }


def monitor(variance, cfg):
    n = cfg["reference"]
    base = variance.iloc[:n].mean()
    if not np.isfinite(base) or base <= 0:
        raise ValueError("The reference variance must be positive")
    ratio = variance.rolling(cfg["window"]).mean() / base
    streak = 0
    for t in range(n, len(ratio)):
        streak = streak + 1 if ratio.iloc[t] > cfg["ratio"] else 0
        if streak == cfg["consecutive"]:
            return ratio, t
    return ratio, None


def replay(frame, cfg):
    high, low = frame.high, frame.low
    if not np.isfinite([high, low]).all() or (low <= 0).any() or (high < low).any():
        raise ValueError("Expected finite high and low prices with high >= low > 0")
    if not frame.date.is_monotonic_increasing or not frame.date.is_unique:
        raise ValueError("Expected one row per date in ascending order")
    h, n, size = cfg["horizon"], cfg["reference"], cfg["refit_rows"]
    if n < 21 + h + size or len(frame) <= n + h:
        raise ValueError("Insufficient history for the requested windows")
    variance = np.log(high / low) ** 2 / (4 * np.log(2))
    x = pd.concat([np.log(variance.rolling(w).mean().clip(lower=1e-12))
                   for w in (1, 5, 22)], axis=1).to_numpy()
    # Row t's label uses sessions t+1 through t+h, available at close t+h.
    y = np.log(variance.rolling(h).mean().shift(-h).clip(lower=1e-12)).to_numpy()
    initial = slice(21, n-h)
    frozen = {name: model.fit(x[initial], y[initial]) for name, model in regressors().items()}
    ratio, t = monitor(variance, cfg)
    if t is None:
        print("No alert. No refit.")
        return ratio, None, None
    end = t - h + 1
    recent = slice(end-size, end)
    refit = {name: clone(model).fit(x[recent], y[recent]) for name, model in frozen.items()}
    if t + 1 >= len(frame) - h:
        raise ValueError("Alert leaves no scorable future dates")
    test = slice(t+1, len(frame)-h)
    print(f"Trigger: {frame.date.iloc[t].date()} (row {t + 1}), ratio {ratio.iloc[t]:.3f}")
    print(f"Refit: {size} rows, last label known on {frame.date.iloc[t].date()}")
    print(f"Scored {len(y[test])} forecast dates per model from {frame.date.iloc[test.start].date()}"
          f" to {frame.date.iloc[test.stop-1].date()}")
    scores = pd.DataFrame({
        label: {k: root_mean_squared_error(y[test], m.predict(x[test])) for k, m in models.items()}
        for label, models in (("Frozen", frozen), ("Refit", refit))
    })
    print(scores.round(4).to_string())
    return ratio, t, scores


BLUE, GRAY, INK, LABEL = "#257de0", "#8f8f8f", "#191919", "#666666"
plt.rcParams.update({
    "font.size": 11, "axes.edgecolor": "#e6e6e6", "axes.labelcolor": LABEL,
    "xtick.color": LABEL, "ytick.color": LABEL, "axes.titlecolor": INK,
    "figure.facecolor": "white", "axes.facecolor": "white",
    "axes.spines.top": False, "axes.spines.right": False,
})


def save(fig, path, source_note):
    fig.text(.01, .01, source_note, fontsize=8.5, color=LABEL)
    fig.tight_layout(rect=(0, .04, 1, 1))
    fig.savefig(path, dpi=170)
    plt.close(fig)


def draw(frame, cfg, ratio, t, scores, out):
    fig, ax = plt.subplots(figsize=(9, 4.6))
    start = cfg["reference"]
    rows = np.arange(start + 1, len(frame) + 1)
    ax.plot(rows, ratio.iloc[start:], lw=1.6, color=BLUE, label="observed ratio")
    ax.axhline(cfg["ratio"], color=LABEL, lw=1.3, ls="--", label="threshold")
    ax.axhline(1, color="#cccccc", lw=.9, zorder=-1)
    if t is not None:
        ax.axvline(t+1, color=GRAY, lw=1)
        ax.scatter(t+1, ratio.iloc[t], s=40, color=INK, zorder=3)
        ax.annotate(f"refit at row {t+1:,}", (t+1, ratio.iloc[t]), xytext=(10, 4),
                    textcoords="offset points", color=INK, fontsize=10)
    ax.set_ylim(bottom=0, top=max(cfg["ratio"], ratio.iloc[start:].max()) * 1.18)
    ax.set_xlim(start+1, len(frame))
    ax.set_xlabel("Session in the synthetic price history")
    ax.set_ylabel("Recent variance / reference variance")
    ax.set_title(f"Drift monitor over {len(rows):,} sessions", loc="left", fontsize=13, fontweight="bold")
    ax.legend(loc="upper right", frameon=False, fontsize=10)
    save(fig, out / "monitor.png", f"Source: synthetic_d1.csv. Window: {cfg['window']} sessions. "
         f"Reference: first {start} sessions. Drawn by replay.py.")
    if scores is None:
        return

    fig, ax = plt.subplots(figsize=(9, 4.8))
    ranked = scores.sort_values("Frozen")
    y = np.arange(len(ranked))
    ax.hlines(y, ranked.Frozen, ranked.Refit, color="#bbbbbb", lw=1.6)
    ax.scatter(ranked.Frozen, y, facecolors="white", edgecolors=LABEL, lw=1.7,
               s=65, zorder=3, label="original fit")
    ax.scatter(ranked.Refit, y, color=BLUE, s=60, zorder=4, label="after refit")
    ax.set_yticks(y, ranked.index)
    ax.set_ylim(len(y)-.45, -1.65)
    ax.set_xlabel("Root mean squared error in log variance (lower is better)")
    ax.legend(loc="upper right", ncol=2, frameon=False, fontsize=10)
    ax.set_title(f"Forecast error on {len(frame)-cfg['horizon']-t-1} dates after the drift alert",
                 loc="left", fontsize=13, fontweight="bold")
    save(fig, out / "scores.png", f"Source: scores.csv. Synthetic data, {cfg['horizon']}-session forecasts "
         f"on {len(frame)-cfg['horizon']-t-1} shared test dates. Drawn by replay.py.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path)
    parser.add_argument("--data", type=Path)
    parser.add_argument("--out", type=Path, default=Path("replay-output"))
    args = parser.parse_args()
    if args.out.exists() and any(args.out.iterdir()):
        parser.error("Choose an empty directory for --out so earlier results stay intact.")
    cfg = settings(args.config)
    if args.data:
        source = args.data
    else:
        with urlopen(FIXTURE, timeout=30) as response:
            source = BytesIO(response.read())
    frame = pd.read_csv(source, parse_dates=["date"])
    ratio, t, scores = replay(frame, cfg)
    args.out.mkdir(exist_ok=True, parents=True)
    (args.out / "settings.yaml").write_text(yaml.safe_dump(cfg, sort_keys=False), encoding="utf-8")
    pd.DataFrame({"date": frame.date, "ratio": ratio.where(frame.index >= cfg["reference"]),
                  "trigger": frame.index == t}).to_csv(args.out / "monitor.csv", index=False)
    if scores is not None:
        scores.to_csv(args.out / "scores.csv", index_label="model")
    draw(frame, cfg, ratio, t, scores, args.out)


if __name__ == "__main__":
    main()
