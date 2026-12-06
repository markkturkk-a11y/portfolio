"""Smoke test of adapter.py on UCI Bike Sharing (CC BY 4.0).

Proves the adapter runs both frozen packages end to end on a non-financial
series. It is NOT the study: permutation counts and seeds are cut to keep it
to a minute or two, so its numbers are not for publication.

    python generalize/smoke_bike.py <dir with day.csv and hour.csv> <out dir>
"""
from __future__ import annotations

import json
import sys
import warnings
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import adapter as A  # noqa: E402

src, out = Path(sys.argv[1]), Path(sys.argv[2])
out.mkdir(parents=True, exist_ok=True)
warnings.simplefilter("ignore")

day = pd.read_csv(src / "day.csv")
df = A.series_frame(day, "dteday", "cnt", symbol="BIKE_DC",
                    keep=["temp", "hum", "windspeed", "workingday", "weathersit"])
print("daily rows", len(df), df["ts"].iloc[0], df["ts"].iloc[-1])

# --- feature_lab: three features, generic outcome ----------------------
cfg = A.general_config(horizons=(1, 7), permutation_n=99, leak_samples=200)
feats = [A.column_feature("temp"), A.column_feature("hum"),
         A.make_feature("noise", lambda d: pd.Series(
             np.random.default_rng(7).standard_normal(len(d)), index=d.index))]
reps = A.check_series(feats, df, cfg, outcome="vs_seasonal")
rows = A.report_rows(reps)
print(rows.to_string(index=False))
rows.to_csv(out / "featurelab_smoke.csv", index=False)

# --- power curve (tiny) -------------------------------------------------
pc = A.power_curve(df, strengths=(0.0, 0.2, 0.5), seeds=range(3), h=1,
                   config=A.general_config(horizons=(1,), permutation_n=49,
                                           leak_samples=50))
print(pc.to_string(index=False))
pc.to_csv(out / "power_smoke.csv", index=False)

# --- deal_lab audit on a decision rule -----------------------------------
# "add a second shift tomorrow when today was warm"; payoff = extra rides
# tomorrow vs today times a margin per ride, minus the shift's cost.
act = df["temp"] > df["temp"].median()
rec = A.decision_record(df, act, horizon=1, value_per_unit=0.5, cost=50.0,
                        outcome="change")
res = A.audit_decisions(rec)
print(json.dumps({k: res[k] for k in ("n", "mean", "ci", "verdict")}, default=str))
print("power:", json.dumps(res["power"], default=str))
(out / "audit_smoke.json").write_text(json.dumps(res, indent=2, default=str))

# --- deal_lab Study: hourly path, daily entry ----------------------------
hour = pd.read_csv(src / "hour.csv")
hour["ts"] = pd.to_datetime(hour["dteday"]) + pd.to_timedelta(hour["hr"], unit="h")
ds = A.series_dataset(hour, "ts", "cnt", "1D", symbol="BIKE_DC")
from deal_lab import Study  # noqa: E402

st = Study([ds], workdir=out / "study", cells=[(1.0, 4), (2.0, 8)],
           train=300, test=100)
print(st.carve_holdout(months=6).to_string(index=False))
st.calibrate(n_null=4, seeds=(0,), effects=(0.0, 0.35), verbose=False)
cells = st.phase0(verbose=False)
print(cells[["k", "H", "status", "dLL", "ci_lo", "eligible", "pass"]].to_string(index=False))
print("verdict:", json.dumps(st.verdict(cells)))
