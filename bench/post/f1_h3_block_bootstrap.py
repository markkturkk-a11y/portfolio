"""F1 (post-hoc follow-up, pre-registered in bench/post/PREREG_followups_2026-11-30.md, commit 5c54a9e):
block-bootstrap CIs of the H3 flip true-rate ratio (with / without displacement), flags (a) disp_a and (b) disp_b.

Not part of the frozen protocols; changes no frozen verdict. Frozen code is imported, never edited.

Steps
  0. reproduction: re-score the DR events of every asset from bench/data with the frozen run_dr_struct.build_events
     and h3_rows; compare flip rows with the committed events.csv and H3 flip rows with the committed h3.csv;
     re-run the frozen P1 (posthoc_run1.p1_h3, seed 0, 2,000 reps) and compare with the committed p1 csv;
     recompute the run2 Katz CIs (DEVIATIONS S2). Any mismatch stops F1.
  1. sanity gate (prereg): counts from the committed events.csv equal h3.csv.
  2. primary: circular moving-block bootstrap over trading-day idx, L in {20, 60, 120}, 10,000 reps, flags share draws.
     pooled run2 (flag b): synchronised blocks on the union calendar (primary) and independent blocks per index.
  3. sensitivity: stationary bootstrap (bench.lib.stats.stationary_bootstrap_idx, mean block L) and i.i.d. over events.

    python bench/post/f1_h3_block_bootstrap.py --data DIR --out DIR
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import platform
import subprocess
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
for p in (ROOT, ROOT / "dr"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from bench import run_common as rc  # noqa: E402
from bench.lib import data, stats  # noqa: E402

BASE_SEED = 20261130
CODES = {"SPY": 1, "QQQ": 2, "GSPC62": 3, "N225": 4, "GDAXI": 5, "FTSE": 6, "POOLED_RUN2": 7}
LS = (20, 60, 120)
REPS = 10_000
CHUNK = 500
RUN2 = ("N225", "GDAXI", "FTSE")

PUBLISHED = {  # (point, lo, hi, source) for flag (b); flag (a) point only
    ("SPY", "b"): (1.49, 0.75, 2.78, "P1 iid bootstrap over events (2,000 reps)"),
    ("QQQ", "b"): (1.85, 1.13, 3.17, "P1 iid bootstrap; 'significant', two-proportion p 0.010"),
    ("GSPC62", "b"): (1.63, 0.65, 3.76, "P1 iid bootstrap"),
    ("N225", "b"): (1.48, 0.92, 2.36, "Katz log CI, DEVIATIONS S2"),
    ("GDAXI", "b"): (1.07, 0.63, 1.82, "Katz log CI, DEVIATIONS S2"),
    ("FTSE", "b"): (1.41, 0.89, 2.25, "Katz log CI, DEVIATIONS S2"),
    ("POOLED_RUN2", "b"): (1.34, 1.01, 1.76, "Katz log CI, DEVIATIONS S2"),
    ("SPY", "a"): (5.18, None, None, "h3.csv"), ("QQQ", "a"): (5.11, None, None, "h3.csv"),
    ("GSPC62", "a"): (20.9, None, None, "h3.csv"), ("N225", "a"): (6.7, None, None, "h3.csv"),
    ("GDAXI", "a"): (6.4, None, None, "h3.csv"), ("FTSE", "a"): (29.9, None, None, "h3.csv"),
}


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def ratio_vec(kw, nw, ko, no):
    """R = (kw/nw)/(ko/no) per replicate; NaN if nw=0, no=0 or kw=ko=0; +inf if ko=0<kw."""
    kw, nw, ko, no = (np.asarray(x, float) for x in (kw, nw, ko, no))
    out = np.full(kw.shape, np.nan)
    ok = (nw > 0) & (no > 0) & ~((kw == 0) & (ko == 0))
    inf = ok & (ko == 0)
    fin = ok & (ko > 0)
    out[inf] = np.inf
    out[fin] = (kw[fin] / nw[fin]) / (ko[fin] / no[fin])
    return out


def summarize(r: np.ndarray) -> dict:
    n_nan = int(np.isnan(r).sum())
    v = r[~np.isnan(r)]
    lo, hi = np.quantile(v, [0.025, 0.975], method="inverted_cdf")
    return {"ci_lo": float(lo), "ci_hi": float(hi), "reps_used": int(len(v)), "reps_nan_dropped": n_nan,
            "reps_inf": int(np.isinf(v).sum()), "share_le_1": float((v <= 1).mean()),
            "share_ge_2": float((v >= 2).mean()), "boot_median": float(np.quantile(v, 0.5, method="inverted_cdf"))}


def mbb_weights(rng, T: int, L: int, pos: np.ndarray, reps: int) -> np.ndarray:
    """Circular moving-block bootstrap: ceil(T/L) starts uniform on 0..T-1, block s..s+L-1 (mod T).
    Returns (reps, len(pos)) multiplicities: how many drawn blocks cover each event's bar."""
    B = math.ceil(T / L)
    out = np.empty((reps, len(pos)), np.int32)
    for c0 in range(0, reps, CHUNK):
        c = min(CHUNK, reps - c0)
        s = rng.integers(0, T, size=(c, B))
        diff = np.zeros((c, T + 1), np.int32)
        row = np.repeat(np.arange(c), B)
        s = s.ravel()
        e = s + L
        np.add.at(diff, (row, s), 1)
        nw = e <= T
        np.add.at(diff, (row[nw], e[nw]), -1)
        wr = ~nw                                       # wrapped: s..T-1 and 0..e-T-1
        np.add.at(diff, (row[wr], np.full(wr.sum(), T)), -1)
        np.add.at(diff, (row[wr], np.zeros(wr.sum(), int)), 1)
        np.add.at(diff, (row[wr], e[wr] - T), -1)
        cov = np.cumsum(diff[:, :T], axis=1)
        out[c0:c0 + c] = cov[:, pos]
    return out


def sb_weights(rng, T: int, L: int, pos: np.ndarray, reps: int) -> np.ndarray:
    """Stationary bootstrap of the bar index (frozen stats.stationary_bootstrap_idx), multiplicity per event bar."""
    out = np.empty((reps, len(pos)), np.int32)
    for r in range(reps):
        cnt = np.bincount(stats.stationary_bootstrap_idx(T, L, rng), minlength=T)
        out[r] = cnt[pos]
    return out


def iid_weights(rng, n: int, reps: int) -> np.ndarray:
    out = np.empty((reps, n), np.int32)
    for r in range(reps):
        out[r] = np.bincount(rng.integers(n, size=n), minlength=n)
    return out


def counts(W: np.ndarray, t: np.ndarray, w: np.ndarray):
    """kw, nw, ko, no per replicate from multiplicities W (reps, n_events)."""
    Wf = W.astype(np.int64)
    return Wf @ (t & w), Wf @ w, Wf @ (t & ~w), Wf @ (~w)


def katz(k1, n1, k0, n0):
    r = (k1 / n1) / (k0 / n0)
    se = math.sqrt(1 / k1 - 1 / n1 + 1 / k0 - 1 / n0)
    return r, r * math.exp(-1.959963984540054 * se), r * math.exp(1.959963984540054 * se)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", required=True, help="bench/data directory (read-only)")
    ap.add_argument("--out", required=True)
    ap.add_argument("--reps", type=int, default=REPS)
    args = ap.parse_args()
    t_start = time.time()
    data.DATA = Path(args.data)          # module attribute only; frozen file unchanged
    out = Path(args.out); out.mkdir(parents=True, exist_ok=True)
    log = []

    def say(s):
        print(s, flush=True); log.append(s)

    from bench import run_dr_struct as rds
    from bench.post import posthoc_run1 as ph

    ev_path = {"run1": ROOT / "bench/results/run1/run_dr_struct/events.csv",
               "run2": ROOT / "bench/results/run2/run_dr_struct/events.csv"}
    h3_path = {k: v.with_name("h3.csv") for k, v in ev_path.items()}
    p1_path = ROOT / "bench/results/run1/posthoc/p1_h3_ratio_ci.csv"
    inputs = {str(p.relative_to(ROOT)): sha256(p) for p in [*ev_path.values(), *h3_path.values(), p1_path]}
    for f in sorted(Path(args.data).glob("*")):
        if f.name.endswith(".parquet") or f.name.startswith("SNAPSHOT"):
            inputs[f"bench/data/{f.name}"] = sha256(f)

    # ---- 0. reproduction ------------------------------------------------------------------------------------------
    frames, flips = {}, {}
    repro = []
    for run in ("run1", "run2"):
        ev_c = pd.read_csv(ev_path[run])
        h3_c = pd.read_csv(h3_path[run])
        for a in rc.assets(run):
            df = rc.load(a)
            frames[a.name] = df
            ev_new, _meta = rds.build_events(df, a.name)
            new_rows = pd.DataFrame(rds.h3_rows(ev_new, a.name, a.first_test_year))
            cols = ["idx", "date", "kind", "true", "disp_a", "disp_b", "label"]
            c = ev_c[ev_c["asset"] == a.name][cols].reset_index(drop=True)
            n_ = ev_new[cols].reset_index(drop=True)
            n_["disp_b"] = n_["disp_b"].astype(float); c = c.copy(); c["disp_b"] = c["disp_b"].astype(float)
            c["label"] = c["label"].astype(str).str.lower(); n_["label"] = n_["label"].astype(str).str.lower()
            ev_equal = c.shape == n_.shape and bool((c.astype(str).values == n_.astype(str).values).all())
            if not ev_equal:
                say(f"  shapes {c.shape} {n_.shape}")
                if c.shape == n_.shape:
                    for col in cols:
                        bad = (c[col].astype(str) != n_[col].astype(str))
                        if bad.any():
                            say(f"  col {col}: {int(bad.sum())} differ, e.g. {c[col][bad].head(3).tolist()} vs "
                                f"{n_[col][bad].head(3).tolist()}")
            hc = h3_c[(h3_c["table"] == "H3") & (h3_c["asset"] == a.name)].reset_index(drop=True)
            hn = new_rows[new_rows["table"] == "H3"].reset_index(drop=True)
            kc = ["kind", "definition", "n_with", "k_with", "n_without", "k_without", "ratio", "p_one_sided"]
            h3_equal = bool(np.allclose(hc[kc[2:]].to_numpy(float), hn[kc[2:]].to_numpy(float), rtol=0, atol=1e-12)
                            and (hc[kc[:2]].values == hn[kc[:2]].values).all())
            repro.append({"check": f"events+h3 rebuilt from bench/data", "asset": a.name, "T_rows": len(df),
                          "events_equal": ev_equal, "h3_H3_rows_equal": h3_equal})
            say(f"repro {a.name}: T={len(df)} events_equal={ev_equal} h3_equal={h3_equal}")
            if not (ev_equal and h3_equal):
                raise SystemExit(f"STOP: reproduction failed for {a.name}")
            f = ev_c[(ev_c["asset"] == a.name) & (ev_c["kind"] == "flip")].reset_index(drop=True)
            flips[a.name] = f
    # frozen P1 re-run
    p1_new = ph.p1_h3()
    p1_old = pd.read_csv(p1_path)
    num = ["n_with", "k_with", "n_without", "k_without", "ratio", "ratio_ci_lo", "ratio_ci_hi",
           "share_boot_ratio_ge_2", "p_one_sided"]
    a_, b_ = p1_old[num].to_numpy(float), p1_new[num].to_numpy(float)
    p1_equal = bool(np.allclose(a_, b_, rtol=0, atol=1e-12, equal_nan=True))
    say(f"repro P1 (seed 0, 2000 reps, frozen posthoc_run1.p1_h3): equal={p1_equal}")
    if not p1_equal:
        raise SystemExit("STOP: P1 reproduction failed")
    p1_b = {r.asset: (r.ratio, r.ratio_ci_lo, r.ratio_ci_hi) for r in p1_new.itertuples()
            if r.kind == "flip" and r.definition == "b"}
    for nm, (pt, lo, hi, _s) in PUBLISHED.items():
        if nm[1] == "b" and nm[0] in p1_b:
            r, l_, h_ = p1_b[nm[0]]
            ok = (round(r, 2), round(l_, 2), round(h_, 2)) == (pt, lo, hi)
            repro.append({"check": "P1 flag b CI vs published (2 dp)", "asset": nm[0], "ok": ok,
                          "value": f"{r:.4f} [{l_:.4f}, {h_:.4f}]"})
            say(f"published P1 {nm[0]}: {r:.4f} [{l_:.4f}, {h_:.4f}] vs {pt} [{lo}, {hi}] ok={ok}")
            if not ok:
                raise SystemExit("STOP: published P1 CI not reproduced")

    # ---- 1. sanity gate + point estimates ------------------------------------------------------------------------
    h3_all = pd.concat([pd.read_csv(h3_path[r]) for r in ("run1", "run2")])
    point = {}
    for nm, f in flips.items():
        t = f["true"].to_numpy(int).astype(bool)
        for d in ("a", "b"):
            w = f[f"disp_{d}"].to_numpy(float)
            assert np.isfinite(w).all()
            w = w == 1
            k1, n1, k0, n0 = int((t & w).sum()), int(w.sum()), int((t & ~w).sum()), int((~w).sum())
            row = h3_all[(h3_all["table"] == "H3") & (h3_all["asset"] == nm) & (h3_all["kind"] == "flip")
                         & (h3_all["definition"] == d)].iloc[0]
            gate = (k1, n1, k0, n0) == (int(row.k_with), int(row.n_with), int(row.k_without), int(row.n_without))
            point[(nm, d)] = (k1, n1, k0, n0, float(ratio_vec([k1], [n1], [k0], [n0])[0]))
            say(f"gate {nm} ({d}): {k1}/{n1} vs {k0}/{n0} ratio {point[(nm, d)][4]:.4f} gate={gate}")
            if not gate:
                raise SystemExit(f"STOP: sanity gate failed {nm} {d}")
            pub = PUBLISHED[(nm, d)][0]
            ok = round(point[(nm, d)][4], 2 if d == "b" else (1 if pub in (20.9, 6.7, 6.4, 29.9) else 2)) == pub
            repro.append({"check": "point estimate vs published", "asset": nm, "definition": d, "ok": ok,
                          "value": point[(nm, d)][4]})
            if not ok:
                raise SystemExit(f"STOP: published point estimate not reproduced {nm} {d}")
    pk = [sum(point[(n, "b")][i] for n in RUN2) for i in range(4)]
    point[("POOLED_RUN2", "b")] = (*pk, float(ratio_vec([pk[0]], [pk[1]], [pk[2]], [pk[3]])[0]))
    say(f"pooled run2 (b): {pk[0]}/{pk[1]} vs {pk[2]}/{pk[3]}")
    if tuple(pk) != (77, 343, 86, 512):
        raise SystemExit("STOP: pooled counts differ from 77/343 vs 86/512")
    for nm in (*RUN2, "POOLED_RUN2"):
        k1, n1, k0, n0, _ = point[(nm, "b")]
        r, lo, hi = katz(k1, n1, k0, n0)
        pub = PUBLISHED[(nm, "b")]
        ok = (round(r, 2), round(lo, 2), round(hi, 2)) == pub[:3]
        repro.append({"check": "Katz CI vs published (2 dp)", "asset": nm, "ok": ok,
                      "value": f"{r:.4f} [{lo:.4f}, {hi:.4f}]"})
        say(f"Katz {nm}: {r:.4f} [{lo:.4f}, {hi:.4f}] vs {pub[:3]} ok={ok}")
        if not ok:
            raise SystemExit("STOP: Katz CI not reproduced")

    # ---- 2/3. bootstraps -----------------------------------------------------------------------------------------
    rows = []

    def add(cell, d, method, L, version, r, k_extra=None):
        k1, n1, k0, n0, pt = point[(cell, d)]
        pub = PUBLISHED.get((cell, d), (None, None, None, ""))
        rows.append({"cell": cell, "run": "run1" if cell in ("SPY", "QQQ", "GSPC62") else "run2",
                     "flag": d, "flag_name": "disp_a (leaky)" if d == "a" else "disp_b (causal)",
                     "method": method, "L": L, "version": version, "k_with": k1, "n_with": n1,
                     "k_without": k0, "n_without": n0, "ratio": pt, **summarize(r),
                     "published_point": pub[0], "published_lo": pub[1], "published_hi": pub[2],
                     "published_source": pub[3], "reps": args.reps, **(k_extra or {})})

    tf = {}
    for nm, f in flips.items():
        t = f["true"].to_numpy(int).astype(bool)
        tf[nm] = (t, f["disp_a"].to_numpy(float) == 1, f["disp_b"].to_numpy(float) == 1, f["idx"].to_numpy(int))

    for nm, (t, wa, wb, pos) in tf.items():
        T = len(frames[nm]); code = CODES[nm]
        for L in LS:
            t0 = time.time()
            W = mbb_weights(np.random.default_rng([BASE_SEED, code, L]), T, L, pos, args.reps)
            for d, w in (("a", wa), ("b", wb)):
                add(nm, d, "moving_block_circular", L, "", ratio_vec(*counts(W, t, w)), {"T": T})
            W = sb_weights(np.random.default_rng([BASE_SEED, code, L]), T, L, pos, args.reps)
            for d, w in (("a", wa), ("b", wb)):
                add(nm, d, "stationary", L, "", ratio_vec(*counts(W, t, w)), {"T": T})
            say(f"{nm} L={L}: {time.time() - t0:.1f}s")
        W = iid_weights(np.random.default_rng([BASE_SEED, code, 0]), len(t), args.reps)
        for d, w in (("a", wa), ("b", wb)):
            add(nm, d, "iid_events", None, "", ratio_vec(*counts(W, t, w)), {"T": T})

    # pooled run2, flag b
    code = CODES["POOLED_RUN2"]
    union = pd.DatetimeIndex(sorted(set().union(*[set(pd.DatetimeIndex(frames[n]["date"])) for n in RUN2])))
    TU = len(union)
    upos = {n: union.get_indexer(pd.DatetimeIndex(pd.to_datetime(flips[n]["date"]))) for n in RUN2}
    for n in RUN2:
        assert (upos[n] >= 0).all()
        assert (pd.DatetimeIndex(frames[n]["date"]).get_indexer(pd.to_datetime(flips[n]["date"]))
                == tf[n][3]).all()
    t_all = np.concatenate([tf[n][0] for n in RUN2]); wb_all = np.concatenate([tf[n][2] for n in RUN2])
    p_all = np.concatenate([upos[n] for n in RUN2])
    for L in LS:
        t0 = time.time()
        W = mbb_weights(np.random.default_rng([BASE_SEED, code, L]), TU, L, p_all, args.reps)
        add("POOLED_RUN2", "b", "moving_block_circular", L, "synchronised_union_calendar",
            ratio_vec(*counts(W, t_all, wb_all)), {"T": TU})
        rng = np.random.default_rng([BASE_SEED, code, L])
        acc = np.zeros((4, args.reps), np.int64)
        for n in RUN2:
            t, _wa, wb, pos = tf[n]
            acc += np.array(counts(mbb_weights(rng, len(frames[n]), L, pos, args.reps), t, wb))
        add("POOLED_RUN2", "b", "moving_block_circular", L, "independent_per_index", ratio_vec(*acc),
            {"T": sum(len(frames[n]) for n in RUN2)})
        W = sb_weights(np.random.default_rng([BASE_SEED, code, L]), TU, L, p_all, args.reps)
        add("POOLED_RUN2", "b", "stationary", L, "synchronised_union_calendar",
            ratio_vec(*counts(W, t_all, wb_all)), {"T": TU})
        rng = np.random.default_rng([BASE_SEED, code, L])
        acc = np.zeros((4, args.reps), np.int64)
        for n in RUN2:
            t, _wa, wb, pos = tf[n]
            acc += np.array(counts(sb_weights(rng, len(frames[n]), L, pos, args.reps), t, wb))
        add("POOLED_RUN2", "b", "stationary", L, "independent_per_index", ratio_vec(*acc),
            {"T": sum(len(frames[n]) for n in RUN2)})
        say(f"pooled L={L}: {time.time() - t0:.1f}s")
    rng = np.random.default_rng([BASE_SEED, code, 0])
    acc = np.zeros((4, args.reps), np.int64)
    for n in RUN2:
        t, _wa, wb, _p = tf[n]
        acc += np.array(counts(iid_weights(rng, len(t), args.reps), t, wb))
    add("POOLED_RUN2", "b", "iid_events", None, "independent_per_index", ratio_vec(*acc), {"T": None})

    res = pd.DataFrame(rows)
    res.to_csv(out / "F1_h3_block_bootstrap.csv", index=False)
    pd.DataFrame(repro).to_csv(out / "F1_reproduction.csv", index=False)
    try:
        commit = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "HEAD"], capture_output=True,
                                text=True).stdout.strip() or None
    except Exception:
        commit = None
    import scipy
    meta = {"prereg": "bench/post/PREREG_followups_2026-11-30.md @ 5c54a9ea5a2b3c55f749d974cf7fe4b750d77fa9",
            "code_commit": commit, "code_sha256": sha256(Path(__file__)), "python": sys.version,
            "platform": platform.platform(), "numpy": np.__version__, "pandas": pd.__version__,
            "scipy": scipy.__version__, "base_seed": BASE_SEED, "codes": CODES, "reps": args.reps,
            "block_lengths": LS, "union_calendar_T": TU, "inputs_sha256": inputs,
            "runtime_s": round(time.time() - t_start, 1), "log": log}
    (out / "F1.json").write_text(json.dumps(meta, indent=1, default=str))
    say(f"done in {time.time() - t_start:.1f}s")


if __name__ == "__main__":
    main()
