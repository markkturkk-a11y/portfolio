"""M5: Chronos-2 zero-shot forecasts of daily closes (PROTOCOL.md section 5 row M5, hypothesis H8).

Runs in the ALGOTRADING_NEW venv (torch 2.11 + CUDA, chronos-forecasting 2.3.2), NOT in the repo venv:
    cd ~/research/portfolio/repo && ~/projects/ALGOTRADING_NEW/.venv/Scripts/python.exe bench/run_chronos.py --run dev
Dev mode runs DEVGOLD only (first test year 2022) and at most 300 test rows per asset.

Method. No model is fitted (zero-shot), so the walk-forward split only defines the test rows: every row of a test
year (run_common / walkforward.yearly_splits, first test year per asset). For each test row t the context is the
last 512 daily closes up to and including t (fewer near the start; rows with fewer than 64 closes are skipped).
Chronos-2 predicts 20 steps ahead (one batched call per chunk of 64 contexts, on the GPU); quantiles 0.1/0.5/0.9
are requested and the median (0.5) is used:
    pred(t, h) = log(median_{step h} / close_t),  h in run_common.HORIZONS (1, 5, 20).
Causality: the context of row t is built only from closes[:t+1]; a self-check (5 random t per asset) rebuilds the
context from df.iloc[:t+1] alone, predicts it singly and requires agreement with the batched prediction (tolerance
1e-4 in log units). A mismatch raises an error.

Outputs (all under run_common.out_dir(run, 'run_chronos')):
  preds_<asset>.parquet   long format, one row per (test date, horizon) with a prediction:
                          date (session date of t, naive), h (1, 5 or 20), pred (log-return forecast, float),
                          task ('return', constant), model ('M5', constant).
                          Only rows with a context of >= 64 closes are present; a date is present for each h.
  summary.json            keys:
                          run                 run name ('dev' or 'run1')
                          model_id            Hugging Face id ('amazon/chronos-2')
                          chronos_version     chronos-forecasting version used (2.3.2)
                          device              CUDA device name used for inference
                          rows                total prediction rows written (all assets, all h)
                          runtime_s           wall-clock seconds for the whole run (model load included)
                          inference_s         wall-clock seconds spent inside the prediction loops (all assets)
                          sec_per_test_row    inference_s / total test rows scored (speed estimate for run1)
                          gpu_peak_mb         peak torch.cuda allocated memory during inference (MiB)
                          gpu_limit_mb        GPU budget (4096 MiB); enforced: predict_contexts raises if exceeded
                          gpu_limit_ok        True when gpu_peak_mb <= gpu_limit_mb (always True in a finished run)
                          ctx                 context length (512)
                          min_ctx             minimum context length for a prediction (64)
                          pred_len            prediction length (20)
                          batch               contexts per batch (64)
                          quantile_levels     [0.1, 0.5, 0.9]; the median is index 1
                          horizons            run_common.HORIZONS
                          release_date        Chronos-2 public release (run_common.CHRONOS_RELEASE, ISO string);
                                              rows on or after it are the 'clean' period, earlier rows are
                                              'possibly contaminated' (PROTOCOL section 5). The parquet has no
                                              flag column (layout fixed: date, h, pred, task, model); the flag is
                                              date >= release_date, applied by run_ml.py (pre_release/post_release
                                              split on the date column).
                          assets              per-asset dict with keys:
                              first_test_year, test_rows (walk-forward test rows), scored_rows (rows with a
                              prediction), skipped_rows (context < 64), pred_rows (rows written to the parquet),
                              post_release_dates (number of dates >= release_date), inference_s,
                              sec_per_test_row, selfcheck_max_abs_diff (log units, 5 random t),
                              selfcheck_t (the 5 checked dates as ISO strings)
                          dev_max_test_rows   cap on test rows per asset in dev mode (300), null in run1
"""
from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

os.environ.setdefault("HF_HUB_OFFLINE", "1")          # model is cached locally; never hit the network

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import torch  # noqa: E402
import chronos  # noqa: E402
from chronos import Chronos2Pipeline  # noqa: E402

from bench import run_common as rc  # noqa: E402
from bench.lib import walkforward  # noqa: E402

MODEL_ID = "amazon/chronos-2"
CTX = 512
MIN_CTX = 64
PRED_LEN = 20
BATCH = 64
QLEV = [0.1, 0.5, 0.9]
MED_IDX = 1                       # position of 0.5 in QLEV
DEV_MAX_TEST_ROWS = 300
DEV_ASSETS = ("DEVGOLD",)
SELFCHECK_N = 5
SELFCHECK_TOL = 1e-4
GPU_LIMIT_MB = 4096
TASK = "return"
MODEL_TAG = "M5"


def context_at(close: np.ndarray, t: int) -> np.ndarray:
    """Closes of the last CTX sessions ending at t (inclusive). Uses close[:t+1] only."""
    return close[max(0, t + 1 - CTX): t + 1]


def check_gpu_limit(peak_mb: float, limit_mb: float = GPU_LIMIT_MB) -> None:
    """Hard guard for the spec's GPU budget: a peak above the limit stops the run (no silent continuation)."""
    if peak_mb > limit_mb:
        raise RuntimeError(f"GPU peak {peak_mb:.0f} MiB exceeds the {limit_mb} MiB limit; lower BATCH")


def predict_contexts(pipe, contexts: list) -> np.ndarray:
    """Median forecast path for each context. Returns array (n, PRED_LEN) of prices (same scale as the input)."""
    tens = [torch.tensor(c, dtype=torch.float32) for c in contexts]
    qs, _ = pipe.predict_quantiles(tens, prediction_length=PRED_LEN, quantile_levels=QLEV)
    out = np.empty((len(contexts), PRED_LEN), dtype=float)
    for j, q in enumerate(qs):
        arr = q.float().cpu().numpy()
        if arr.shape != (1, PRED_LEN, len(QLEV)):
            raise RuntimeError(f"unexpected Chronos output shape {arr.shape}")
        out[j] = arr[0, :, MED_IDX]
    check_gpu_limit(torch.cuda.max_memory_allocated() / 2**20)
    return out


def run_asset(pipe, asset, df: pd.DataFrame, run: str, stats: dict) -> pd.DataFrame:
    close = df["close"].to_numpy(float)
    dates = pd.DatetimeIndex(df["date"])
    splits = walkforward.yearly_splits(dates, asset.first_test_year, embargo=rc.EMBARGO, max_h=max(rc.HORIZONS))
    test_idx = np.concatenate([te for _, _, te in splits]) if splits else np.array([], dtype=int)
    if run == "dev":
        test_idx = test_idx[:DEV_MAX_TEST_ROWS]
    scored = [int(t) for t in test_idx if t + 1 >= MIN_CTX]
    skipped = len(test_idx) - len(scored)

    # ---- inference, batched ----
    med_path = np.empty((len(scored), PRED_LEN), dtype=float)
    t0 = time.time()
    for s in range(0, len(scored), BATCH):
        chunk = scored[s:s + BATCH]
        ctxs = [context_at(close, t) for t in chunk]
        med_path[s:s + len(chunk)] = predict_contexts(pipe, ctxs)
    infer_s = time.time() - t0

    # ---- truncation self-check: context from df.iloc[:t+1] alone must reproduce the batched prediction ----
    rng = np.random.default_rng(0)
    pick = rng.choice(len(scored), size=min(SELFCHECK_N, len(scored)), replace=False) if scored else []
    max_diff = 0.0
    checked = []
    for k in pick:
        t = scored[k]
        trunc = df.iloc[: t + 1]
        single = predict_contexts(pipe, [context_at(trunc["close"].to_numpy(float), t)])[0]
        d = float(np.max(np.abs(np.log(single / med_path[k]))))
        max_diff = max(max_diff, d)
        checked.append(str(dates[t].date()))
        if d > SELFCHECK_TOL:
            raise AssertionError(f"{asset.name}: truncation self-check failed at t={t}: |diff| log = {d:.3g}")

    # ---- long output: log-return forecast per horizon ----
    rows = []
    for k, t in enumerate(scored):
        lc = np.log(close[t])
        for h in rc.HORIZONS:
            rows.append((dates[t], h, float(np.log(med_path[k, h - 1]) - lc)))
    out = pd.DataFrame(rows, columns=["date", "h", "pred"])
    out["task"] = TASK
    out["model"] = MODEL_TAG
    out["date"] = pd.to_datetime(out["date"])
    out["h"] = out["h"].astype("int64")
    out["pred"] = out["pred"].astype(float)

    n_post = int(out.loc[out["h"] == rc.HORIZONS[0], "date"].ge(rc.CHRONOS_RELEASE).sum())
    stats["inference_s"] += infer_s
    stats["test_rows"] += len(test_idx)
    stats["scored_rows"] += len(scored)
    stats["assets"][asset.name] = {
        "first_test_year": asset.first_test_year,
        "test_rows": int(len(test_idx)),
        "scored_rows": len(scored),
        "skipped_rows": int(skipped),
        "pred_rows": int(len(out)),
        "post_release_dates": n_post,
        "inference_s": round(infer_s, 3),
        "sec_per_test_row": round(infer_s / max(len(scored), 1), 4),
        "selfcheck_max_abs_diff": max_diff,
        "selfcheck_t": checked,
    }
    return out


def main():
    ap = argparse.ArgumentParser(description="M5 Chronos-2 zero-shot daily-close forecasts")
    ap.add_argument("--run", default="dev", choices=["dev", "run1"])
    ap.add_argument("--assets", nargs="*", default=None)
    args = ap.parse_args()

    if not torch.cuda.is_available():
        raise RuntimeError("CUDA not available; refusing to run Chronos-2 on CPU for the benchmark")
    names = args.assets or (list(DEV_ASSETS) if args.run == "dev" else None)
    assets = rc.assets(args.run, names)
    if not assets:
        raise SystemExit("no assets selected")
    if max(rc.HORIZONS) > PRED_LEN:
        raise SystemExit("PRED_LEN must cover run_common.HORIZONS")

    out = rc.out_dir(args.run, "run_chronos")
    device = torch.cuda.get_device_name(0)
    t_start = time.time()
    pipe = Chronos2Pipeline.from_pretrained(MODEL_ID, device_map="cuda")
    torch.cuda.reset_peak_memory_stats()

    stats = {"inference_s": 0.0, "test_rows": 0, "scored_rows": 0, "assets": {}}
    total_rows = 0
    for a in assets:
        df = rc.load(a)
        preds = run_asset(pipe, a, df, args.run, stats)
        preds.to_parquet(out / f"preds_{a.name}.parquet", index=False)
        total_rows += len(preds)
        print(f"{a.name}: {len(preds)} rows, {stats['assets'][a.name]['sec_per_test_row']} s/row, "
              f"selfcheck max|diff|={stats['assets'][a.name]['selfcheck_max_abs_diff']:.2e}", flush=True)

    gpu_peak = torch.cuda.max_memory_allocated() / 2**20
    check_gpu_limit(gpu_peak)     # already enforced per batch in predict_contexts; re-checked for the summary

    summary = {
        "run": args.run,
        "model_id": MODEL_ID,
        "chronos_version": chronos.__version__ if hasattr(chronos, "__version__") else "2.3.2",
        "device": device,
        "rows": total_rows,
        "runtime_s": round(time.time() - t_start, 2),
        "inference_s": round(stats["inference_s"], 2),
        "sec_per_test_row": round(stats["inference_s"] / max(stats["scored_rows"], 1), 4),
        "gpu_peak_mb": round(gpu_peak, 1),
        "gpu_limit_mb": GPU_LIMIT_MB,
        "gpu_limit_ok": bool(gpu_peak <= GPU_LIMIT_MB),
        "ctx": CTX,
        "min_ctx": MIN_CTX,
        "pred_len": PRED_LEN,
        "batch": BATCH,
        "quantile_levels": QLEV,
        "horizons": list(rc.HORIZONS),
        "release_date": str(rc.CHRONOS_RELEASE.date()),
        "assets": stats["assets"],
        "dev_max_test_rows": DEV_MAX_TEST_ROWS if args.run == "dev" else None,
    }
    rc.write_json(out / "summary.json", summary)
    print(f"done: {total_rows} rows in {summary['runtime_s']} s, GPU peak {gpu_peak:.0f} MiB", flush=True)


if __name__ == "__main__":
    main()
