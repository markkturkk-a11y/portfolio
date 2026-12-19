"""Exploratory checks for the separate synthetic replay.

Run python -m examples.retraining.sensitivity from the repository root.
The only parameter changed between fits is the retraining window. The seed
sweep counts first alerts without fitting models or injecting regime breaks.
"""
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path

import numpy as np
import pandas as pd

from . import replay
from bench.tests.fixtures.make_synthetic_d1 import build_csv_text

ROOT = Path(__file__).resolve().parent
DATA = ROOT.parents[1] / "bench/tests/fixtures/synthetic_d1.csv"


def compare_windows(frame, cfg):
    other = []
    baseline = None
    original_rows = cfg["reference"] - cfg["horizon"] - 21
    for n in (126, 252, 504, original_rows):
        with redirect_stdout(StringIO()):
            _, t, scores = replay.replay(frame, {**cfg, "refit_rows": n})
        if t is None:
            raise ValueError("This comparison needs an alert. Use the supplied settings.")
        if baseline is None:
            baseline, trigger = scores.Frozen, t
        if t != trigger or not np.allclose(scores.Frozen, baseline, atol=1e-10, rtol=0):
            raise ValueError("Trigger date or initial forecasts changed")
        relative = 100 * (scores.Refit / scores.Frozen - 1)
        other.append(scores.assign(training_rows=n, change_pct=relative,
                                   trigger_session=t + 1,
                                   test_dates=len(frame)-cfg["horizon"]-t-1))
        print(f"{n} rows: {(relative < 0).sum()} of {len(relative)} improved, "
              f"median change in RMSE {relative.median():+.3f}%")
    return pd.concat(other).rename_axis("model").reset_index()


def first_alert(seed, cfg):
    prices = pd.read_csv(StringIO(build_csv_text(seed)))
    variance = np.log(prices.high / prices.low) ** 2 / (4 * np.log(2))
    _, t = replay.monitor(variance, cfg)
    return t + 1 if t is not None else pd.NA


def main():
    cfg = replay.settings(ROOT / "settings.yaml")
    if DATA.read_text(encoding="utf-8") != build_csv_text():
        raise ValueError("The synthetic price fixture differs from its generator")
    frame = pd.read_csv(DATA, parse_dates=["date"])
    scores = compare_windows(frame, cfg)
    alerts = pd.DataFrame({"seed": range(1000)})
    alerts["first_alert_session"] = pd.array(
        [first_alert(i, cfg) for i in alerts.seed], dtype="Int64")
    print(f"Histories with an alert: {alerts.first_alert_session.count()} of {len(alerts)}")
    out = Path("sensitivity-output")
    out.mkdir(exist_ok=False)
    scores.to_csv(out / "windows.csv", index=False)
    alerts.to_csv(out / "alerts.csv", index=False)


if __name__ == "__main__":
    main()
