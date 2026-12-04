# Beyond markets: is there enough data to decide?

Feature Lab and Decision Lab were built for prices, but inside they rely on general statistics. This study ran
them, unchanged, on two public datasets that have nothing to do with markets: daily bike rentals (standing in
for a café's customers) and two years of orders from a UK online shop. Nothing under `packages/` was modified,
and the thresholds were fixed in a protocol committed before the shop data was downloaded.

The bike data had been seen before that protocol: a smoke run of the adapter explored it, and the outcome, the form
of the positive control, the embargo and the block length were chosen after that run
([protocol §0.1](PREREG_2026-11-30.md)). The shop data was first downloaded 11 minutes after the protocol was
committed. The shop run stopped with an error in R3, before its power curve had started. After a fix, made once
the error was seen, R3 was run again and the power curve ran for the first time ([`RESULTS.md`](RESULTS.md),
deviation 3).

[Back to the main page](../README.md)

## Results against the pre-registered checks

| Check | Bike rentals | Online shop |
|---|---|---|
| A feature that reads the future is caught | met: both planted look-ahead features caught | met: both caught |
| Pure noise is rejected | met: 0 of 20 noise features passed | met: 0 of 20 |
| A real or planted effect is found | **not met**: the planted effect was found in 20 of 20 seeds, but the positive control failed the false-discovery step, so negative results on this dataset are reported as uninterpretable | met: planted effect found in 20 of 20 seeds |
| With too little data the answer is "not enough data" | met | met |

A third planted case, the outcome stored as an ordinary column, passed the leakage check on both datasets, as
the protocol predicted. The check tests which rows a feature reads, not when a column became known; that limit
is documented.

## The café question

Rule: add a shift tomorrow when today is warmer than the last four weeks. Payoff per decision = 2 × extra
customers − 300.

| Data | Decisions | Mean payoff | 95% interval | Verdict |
|---|---|---|---|---|
| first 60 days | 26 | +248 | −50 to +755 | not enough data yet |
| first year | 174 | −101 | −566 to +521 | not distinguishable from zero |
| two years | 343 | +25 | −367 to +434 | not distinguishable from zero |

Warm days were clearly busier than random days: the rule's mean ranked above all 200 random-day placebos. The
extra customers still did not reliably pay for the shift: the two-year average was +25 per decision, with a 95%
interval from −367 to +434 that includes losses. About 38,000 decisions would be needed to tell an average of +25
apart from zero.

## Files

| File | What it is |
|---|---|
| [`PREREG_2026-11-30.md`](PREREG_2026-11-30.md) | the protocol, committed before the run |
| [`RESULTS.md`](RESULTS.md) | every number, the verdicts, and eight logged deviations |
| [`PAPER.md`](PAPER.md) | the write-up used for the research site |
| `adapter.py`, `run_generalize.py`, `summarise.py`, `fetch_data.py` | the adapter, the run, the scoring and the download with hashes |
| `results/` | CSV and JSON for every block, and the data snapshot hashes |
| `test_adapter.py` | 16 tests |

## Run it

From the repository root, after `make install`:

```bash
python generalize/fetch_data.py                     # both UCI datasets into generalize/data/, with their SHA-256 in SNAPSHOT.json
python generalize/run_generalize.py --help
python generalize/run_generalize.py bike generalize/data/bike out/bike --dry
```

The `--dry` run takes a few seconds and reproduces every committed café decision row in
`results/bike/decisions.csv`: the number of decisions, the mean, the interval and the verdict for all 12 rows.
The [Colab notebook](../notebooks/start_here.ipynb) runs the café rule without a local checkout.
