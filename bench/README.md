# Pre-registered benchmark

I fixed the hypotheses, data sources and pass criteria before each run. Run 1 covered SPY, QQQ and the 1962–1993 S&P 500 series. Run 2 covered the Nikkei 225, DAX and FTSE 100. The [run 2 record](RUN2.md) includes the correction to the original reversal statistic.

The [training script](run_ml.py) and [walk-forward splits](lib/walkforward.py) use annual evaluation windows. See the [Feature Lab configuration](results/run1/run_feature_lab/config_run1.yaml) for the recorded YAML settings. A later [synthetic retraining example](../examples/retraining) uses a variance alert and has its own data and instructions.

Run `python3 bench/verify_key_numbers.py` from the repository root to check the published numbers against the stored results. It requires no download. The benchmark test suite also runs offline. Two tests need the private leakcheck hit list and one needs PyTorch for Chronos-2.

[Back to the main page](../README.md)

## Read in this order

1. [`RUN.md`](RUN.md): what ran, the verdict for every hypothesis, the errata, the post-hoc checks and 14 lessons.
2. [`RUN2.md`](RUN2.md): the second run, written to fix run 1's protocol errors.
3. [`DEVIATIONS.md`](DEVIATIONS.md): every change after a freeze, with its date and reason (D1–D9, R1–R13, S1–S8).
4. [`PROTOCOL.md`](PROTOCOL.md) and [`PROTOCOL_run2.md`](PROTOCOL_run2.md): the frozen rules. Their SHA-256 hashes
   have not changed since the freeze ([evidence](../docs/evidence.md)).

## What it tests

| Hypothesis | What a pass would mean |
|---|---|
| H6, the positive control | volatility is predictable, so the pipeline can find a real effect; if it fails the run is void |
| H1, H2 | technical and Dealing Range features carry no information about direction |
| H3 | displacement at least doubles how often a Dealing Range reversal holds |
| H4 | no model beats a naive baseline on direction |
| H5 | no strategy beats buy-and-hold after costs and deflation for the number of variants |
| H7 | seven known coding errors (I1–I7), injected one at a time: I1–I4 and I7 were predicted to fake a significant result, I5 to move the score by less than 0.01, I6 to inflate the win rate; I8 is a consistency check |
| H8, H9 | Chronos-2 has no clean edge; momentum found on Moscow Exchange data carries over to SPY and QQQ |

The model ladder runs from fixed rules through ridge and logistic regression, CatBoost, a hidden Markov model and
the Chronos-2 forecasting model, and repeats the learned models on 20 columns of pure noise. Testing uses an
expanding walk-forward with yearly refits and a 20-day embargo, stationary bootstrap intervals,
Benjamini-Hochberg control, Diebold-Mariano tests with Newey-West errors and the deflated Sharpe ratio over 70
distinct strategy variants.

## Layout

| Path | Contents |
|---|---|
| `fetch_yahoo.py`, `SNAPSHOT*.json` | the public-data fetcher and the SHA-256 snapshot of what each run used |
| `run_*.py`, `run1.sh`, `run2.sh` | one runner per study; `run1.sh` and `run2.sh` are the scripts the runs used, kept as they ran (they expect the original Windows setup) |
| `lib/` | features, walk-forward splits, models, statistics |
| `bugs/` | the injected errors I1–I7 and the consistency check I8 |
| `post/`, `results/*/post*` | post-hoc analyses and calibration, labelled as post hoc |
| `results/run1/`, `results/run2/` | outputs as generated, including `REPORT.md` and every CSV behind the figures |
| `tests/` | unit tests; the 7 that used the unpublished development data run on a committed synthetic fixture. 138 pass in CI; 3 skip there (2 need the unpublished hit list, 1 needs PyTorch) |

## Run it

The quickest check is from the repository root: `make install`, then `make verify` (the Dealing Range test H3,
about 15 seconds with the download) and `make verify-bugs` (the bug-injection test without I7, about 20 seconds).
See [Reproduce](../README.md#reproduce) for the expected output.

```bash
pip install -r bench/requirements.txt          # or bench/requirements-run1.txt for run 1's exact versions (Python 3.12)
pip install -e packages/feature_lab -e packages/deal_lab
python -m pytest bench/tests                   # no data needed: 138 passed, 3 skipped
python bench/fetch_yahoo.py                    # public daily data, no key
python bench/run_dr_struct.py --run run1       # H3 in a few seconds
python bench/run_bugs.py --run run1 --skip-i7  # H7 without I7, written to results/run1/run_bugs_no_i7/
python bench/verify_key_numbers.py             # published headline numbers against the result files: 77 OK
```

The [`Makefile`](../Makefile) shows how `compare_results.py` checks a rerun against the committed file. Two more
scripts are kept as the runs used them and were not rerun for this copy: `bash bench/run1.sh` (the full run, 3.5
hours on the original Windows machine) and `python bench/post/rebuild_report.py` (rebuilds `REPORT.md` from the
outputs).

Yahoo revises historical prices. On a previous download the hashes differed from `SNAPSHOT.json`, but H3 still matched within 1e-9 and the bug-injection figures within 0.2% relative error. A new download can produce different results. I7 requires prediction files from `run_ml.py` that are absent from this repository.

The Chronos-2 step needs its own environment (PyTorch, `chronos-forecasting`); set `BENCH_CHRONOS_PY` to its
Python. Absolute paths in the committed logs were replaced with `<repo>` and `<home>` before publication. Runner
docstrings still describe the original Windows setup; public usage is `python bench/<runner>.py --run run1`.

## Added after the runs

These were added in December 2026 so that readers can rerun the headlines. None changes a default or a committed
result:

- `run_bugs.py --skip-i7`, an opt-in flag that leaves out I7 and writes to `results/<run>/run_bugs_no_i7/`;
- an optional `configure` hook in `run_common.parse_args`, used by that flag;
- `compare_results.py`, which compares two result files cell by cell with a tolerance and can read the committed
  version as `git:HEAD:<path>`;
- `requirements-run1.txt`, with the exact versions listed in [`RUN.md`](RUN.md).
