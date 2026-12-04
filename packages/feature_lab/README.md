# Feature Lab (package `feature_lab`)

Feature Lab answers one question about a candidate input to a prediction model: does it carry real information
about what comes next, or does it only look useful because it peeks at the future or fits by chance? It returns
PASS, WARN or FAIL per horizon. Built 21 July to 1 August 2026; 72 tests (71 on the instrument and one check of
its agent rule file).

[Back to the main page](../../README.md) · how it works: kind-aware rank IC on each chronological fold, with an
embargo trimmed at the fold edges; block permutation p-values; Benjamini-Hochberg per horizon across the features
checked together in one batch; and a truncation proof that recomputes each feature on data cut at sampled dates
(a sampled check, so a leak that touches only a few rows can slip through). The rules that bind AI coding agents
working on it are in [`AGENTS.md`](AGENTS.md).

## Try it in one command

    pip install -e packages/feature_lab
    featurecheck demo

The demo runs fast mode on bundled synthetic daily data (not market data) with two bundled features: an honest
one and one with a planted look-ahead (`shift(-1)`). Expected output:

    dist_from_ema20      FAST  IC(h=4)=-0.1032 leak:ok  (indicative)
    leaky_next_return    FAST  IC(h=4)=0.4779 leak:LEAK  (indicative)

The planted leak gives the larger IC; the truncation proof is what flags it. The demo data is
`bench/tests/fixtures/synthetic_d1.csv` with a symbol column added; `examples/make_demo_data.py --check` confirms
that it still matches.

## Known issues (to be fixed in 1.1)

An audit before the benchmark, run by an AI subagent and checked with short demonstrations, found these in
version 0.1 ([`AUDIT.md`](AUDIT.md)). They are not fixed yet, because the benchmark used this version frozen.

| Severity | Issue | Effect |
|---|---|---|
| high | With three folds (fast mode) the sign-consistency check cannot fail | any three nonzero fold ICs pass it |
| high | Fast mode runs no significance test: its false-discovery flag is set to True | a fast PASS involves no test; 15 of 200 pure-noise features reached PASS in fast mode |
| high | For categorical features the IC is a correlation ratio, which is never negative | the sign check cannot fail for them |
| medium | That correlation ratio is biased upward in small samples | categorical noise clears the 0.02 IC floor |
| medium | The overall verdict is the best of three horizons, with the false-discovery correction applied per horizon | up to three tries at 5% without a correction across horizons |
| medium | The truncation proof samples positions | a leak on 1% of bars was missed in 4 of 20 seeds with 200 samples |

How the benchmark dealt with them: it ran full mode only, so the two fast-mode issues did not apply, and rule
[D5](../../bench/DEVIATIONS.md) reports a categorical PASS, or one that does not survive Benjamini-Hochberg across
all horizons and features of its asset, as "PASS (weak)". The low-severity items are listed in the audit.

## Development record

106 candidate features were screened in three batches on development data (broker data, not published). 33 failed
on every dataset and are kept, not deleted, in `features/failed/`. In my unpublished development log (not
reproducible here), the survivors were weak (|IC| about 0.02 to 0.06) and mostly one short-horizon reversal signal
in different wrappers. In the pre-registered benchmark Feature Lab issued 684 verdicts with 0 leakage failures; a
post-hoc calibration passed 0 of 200 noise features.

## Install

Python 3.11 or newer. From the root of this repository:

    pip install -r packages/feature_lab/requirements.txt
    pip install -e packages/feature_lab

## Data (yours, local, gitignored)

The package never downloads data. Place OHLCV parquet files under `data/<tf>/<symbol>/` next to the package
(e.g. `data/h1/EURUSD/`), or anywhere else and pass `--data-root DIR`. If the files are missing, `featurecheck`
prints one line on stderr saying where it looked and exits with code 2.

To check that your data matches the data behind earlier results, you need a `data.lock.json` for that data. It is
not shipped with this repository. Put it in this folder and run:

    python -m feature_lab.datahash check   # must match data.lock.json

To create one from your own data, run `python -m feature_lab.datahash write`. Without a lock file, `check` exits 1
with "lock file not found".

## Write a feature

See `features/example_dist_ema20.py`. A feature is a module with `META` + `compute(df) -> Series`. `compute` must
be causal: the value at row i uses only rows 0..i.

## Check it

    featurecheck fast features/example_dist_ema20.py --symbol EURUSD --tf h1                    # indicative only
    featurecheck full features/example_dist_ema20.py --symbol EURUSD --tf h1                    # authoritative
    featurecheck full "features/*.py" --symbol EURUSD --tf h1 --data-root data                  # batch (FDR)

Only full mode counts (see Known issues). Full runs write a report folder under `runs/`.

## Rules

See [`AGENTS.md`](AGENTS.md): the sanctioned experiment loop and the hard rules for coding agents.
