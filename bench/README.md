# Pre-registered benchmark

Two benchmark runs whose hypotheses, data, tests and pass lines were committed before the study's data was
downloaded, and which then ran exactly once. Run 1: SPY, QQQ and the S&P 500 from 1962 to 1993. Run 2: the Nikkei 225, DAX
and FTSE 100, markets never used in development. In CI, 138 unit tests pass without any downloaded data and 3 are
skipped: 2 need the unpublished leakcheck hit list and 1 needs PyTorch for Chronos-2.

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

A fresh download has different SHA-256 hashes from `SNAPSHOT.json`, because Yahoo revises old prices a little.
H3 counts flips and reproduces cell for cell (within 1e-9); the bug-injection numbers reproduce within 0.2%
relative. I7 needs the prediction files of `run_ml.py`, which are not committed.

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
