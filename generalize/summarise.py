"""Score the pre-registered claims C1-C4 from the result files.

    python generalize/summarise.py <results dir>    (expects bike/ and retail/ inside)

Writes <results dir>/claims.json and two chart-ready CSVs for the site:
power_curves_all.csv (detection rate by strength and sample length) and
verdicts_small_vs_full.csv (each decision arm with its verdict word).
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pandas as pd

R = Path(sys.argv[1])
ok_small = ("INSUFFICIENT", "NOT DISTINGUISHABLE FROM ZERO")
claims, small_rows = {}, []

for ds in ("bike", "retail"):
    d = R / ds
    scr, leak = pd.read_csv(d / "screen.csv"), pd.read_csv(d / "leak_controls.csv")
    pc, dec = pd.read_csv(d / "power_curve.csv"), pd.read_csv(d / "decisions.csv")
    h1 = 1
    # C1
    l12 = leak[leak["feature"].str.startswith(("L1", "L2")) & (leak["h"] == h1)]
    c1 = {"caught": int((~l12["leak_ok"]).sum()), "of": int(len(l12)),
          "L3_passed_proof": bool(leak[leak["feature"].str.startswith("L3")]["leak_ok"].iloc[0])}
    # C2
    nz = scr[(scr["group"] == "noise") & (scr["h"] == h1)]
    hits = nz[nz["verdict"].isin(["PASS", "WARN"])]["feature"].tolist()
    c2 = {"noise_pass_or_warn": len(hits), "of": int(len(nz)), "which": hits,
          "met": len(hits) <= 1}
    # C3
    full_len = pc["length"].iloc[0]
    at05 = pc[(pc["length"] == full_len) & (pc["strength"] == 0.5)]
    det05 = float(at05["detection"].iloc[0]) * int(at05["n"].iloc[0])
    c3 = {"planted_0.5_detected": det05, "of": int(at05["n"].iloc[0]),
          "planted_met": det05 >= 16}
    if ds == "bike":
        pcr = scr[(scr["feature"] == "temp_anom28") & (scr["h"] == h1)].iloc[0]
        c3["positive_control_verdict"] = pcr["verdict"]
        c3["positive_control_ic"] = pcr["ic"]
        c3["positive_control_met"] = pcr["verdict"] in ("PASS", "WARN") and pcr["ic"] > 0
        c3["met"] = c3["planted_met"] and c3["positive_control_met"]
    else:
        c3["met"] = c3["planted_met"]
    fp = pc[pc["strength"] == 0.0][["length", "detection", "n"]]
    c3["false_positive_at_strength_0"] = {r.length: round(r.detection * r.n) for r in fp.itertuples()}
    c3["mde_by_length"] = {k: (None if pd.isna(v) else float(v))
                           for k, v in pc.groupby("length")["mde_strength"].first().items()}
    # C4
    arms = []
    short_pc = pc[pc["rows"] == 60]
    arms.append({"arm": "power curve, 60 periods",
                 "result": f"max detection {short_pc['detection'].max():.2f}",
                 "met": bool(short_pc["detection"].max() == 0)})
    h_long = max(scr["h"])
    long_rows = scr[scr["h"] == h_long]
    extra = {"arm": f"screen h={h_long} (expectation of section 1.3/2.3, not in the C4 list)",
                 "result": f"{int(long_rows['assessable'].sum())} of {len(long_rows)} assessable; "
                           f"{int(long_rows['verdict'].isin(['PASS','WARN']).sum())} PASS/WARN",
                 "met": bool((~long_rows["assessable"]).all()
                             and not long_rows["verdict"].isin(["PASS"]).any())}
    small_names = (["D1_first_60_days"] if ds == "bike" else ["R2_first_20", "R4_monthly_growth"])
    for name in small_names:
        r = dec[(dec["arm"] == name) & (dec["gating"])].iloc[0]
        arms.append({"arm": name, "result": f"n={r['n']}, {r['verdict_word']}",
                     "met": r["verdict_word"] in ok_small})
    c4 = {"arms": arms, "met": all(a["met"] for a in arms), "extra": extra}
    claims[ds] = {"C1": {**c1, "met": c1["caught"] == c1["of"] == 2},
                  "C2": c2, "C3": c3, "C4": c4}
    for r in dec[dec["gating"]].itertuples():
        small_rows.append({"dataset": ds, "arm": r.arm, "n": r.n, "mean": r.mean,
                           "ci_lo": r.ci_lo, "ci_hi": r.ci_hi, "mde": r.mde,
                           "decisions_needed_for_observed": r.decisions_needed_for_observed,
                           "verdict_word": r.verdict_word})

claims["C1_overall"] = sum(claims[d]["C1"]["caught"] for d in ("bike", "retail"))
(R / "claims.json").write_text(json.dumps(claims, indent=2, default=str))
pcs = [pd.read_csv(R / ds / "power_curve.csv").assign(dataset=ds) for ds in ("bike", "retail")]
pd.concat(pcs)[["dataset", "length", "rows", "strength", "detection", "n", "mean_ic",
                "mde_strength"]].to_csv(R / "power_curves_all.csv", index=False)
pd.DataFrame(small_rows).to_csv(R / "verdicts_small_vs_full.csv", index=False)
print(json.dumps(claims, indent=2, default=str))
