# leakcheck

[Back to the main page](../../README.md) · version 0.2.0 ([changelog](CHANGELOG.md)) · 38 tests.
On the eight cases injected in the benchmark (seven errors and one consistency check) it flags four; the misses
need the meaning of the code, which a line scanner cannot see.

**Where the rules came from.** The ten patterns come from trading-leakage-check, a Claude Code skill in my private
research repository, committed on 19 October 2026 with the AI coding assistant as co-author. Its checklist
describes seven errors that an audit of that repository had found the day before. I packaged the patterns as this
tool and evaluated them on the benchmark's injected bugs ([EVAL.md](EVAL.md)); I did not write them by hand.

A small, dependency-free Python scanner that flags lines in trading code which often hide look-ahead bias
(using information from after a decision point) or selection bias (tuning on a hold-out).

**It is a heuristic.** Every hit is a line for a human or an agent to review against
[docs/CHECKLIST.md](docs/CHECKLIST.md). A hit is not a verdict, and a clean scan does not mean the code is
free of leakage. The rules look at single lines of text; they do not follow data flow. See
[EVAL.md](EVAL.md) for how well they perform on a small baseline set.

## The rules

Each rule is one or more regular expressions matched against each line (comment lines are skipped).

| Rule id | Checklist section | What it flags |
|---|---|---|
| `1 forming bar` | 1 | MetaTrader 5 `copy_rates_from_pos(..., 0, ...)`, `copy_rates_from`, `copy_rates_range`: these can include the bar that is still forming |
| `2 pause in iterations` | 2 | `pause`, `cooldown`, `wait`, `skip`, `block` or `cd` decremented by 1 inside a loop (a pause counted in iterations rather than bars) |
| `3 MT5 time as UTC` | 3 | `unit="s"` together with `utc=True` in a time conversion (broker server time is not UTC) |
| `3 wall clock vs bar time` | 3 | `datetime.utcnow()`, `datetime.now()`, `pd.Timestamp.now()` (wall clock compared with bar time) |
| `4 HTF alignment` | 4 | `.resample(`, `merge_asof(`, `.ffill(`, `method="ffill"` (a higher timeframe or external series may be joined before it is known) |
| `4 future shift` | 4 | `.shift(-<digit>)`, `center=True`, `.bfill(`, `method="bfill"` (values taken from later rows) |
| `5 selection on test` | 5 | a test, hold-out or out-of-sample name on the same line as `idxmax`, `argmax`, `max(`, `best`, `threshold` or `thr` (choosing on the evaluation data) |
| `6 SL/TP inside bar` | 6 | a `high`/`low` comparison against a `tp`/`sl`/`take`/`stop`/`target` level (the order of stop and target within one bar) |
| `7 filled-only sample` | 7 | `filled`, `executed`, `is_fill` or `fill_ok` used as `== True`, as an index or as a call argument (sample selected by execution) |

Nine rule ids in seven checklist sections, ten patterns (sections 1, 3 and 4 have two patterns each). Their
exact text is in `leakcheck/scan.py` (`RULES`).

## Install and run

No third-party dependencies; Python 3.9 or newer.

```sh
pip install ./packages/leakcheck          # optional; or run from the source tree
python -m leakcheck path/to/code.py other_dir/
python -m leakcheck --help
python -m leakcheck --version             # leakcheck 0.2.0
```

Run from `packages/leakcheck` without installing:

```sh
python -m leakcheck ../../bench/lib
```

Paths can be files or directories (scanned recursively for `.py`, `.mq5`, `.mqh` and `.ipynb`). Directories named
`.venv`, `venv`, `site-packages` and `.git` are skipped. With no path, the current directory is scanned.
Notebooks are read as JSON and only their code cells are scanned; a notebook that is not valid JSON is scanned as
plain text.

Output, one line per hit:

```
path/to/file.py:12: [4 future shift] aligned = features.shift(-1)
-- 1 hits (heuristic; review each against docs/CHECKLIST.md)
```

A hit in a notebook is reported as `path:cell N:line`.

Exit codes: `0` no hits, `1` at least one hit, `2` a path that does not exist (with a one-line message on stderr,
for example `leakcheck: error: path does not exist: X`).

From Python:

```python
from leakcheck import scan_file

for hit in scan_file("strategy.py"):
    print(hit.line, hit.rule, hit.text)
```

## Tests

```sh
cd packages/leakcheck
python -m pytest tests/test_scan.py     # needs pytest (development only; the package itself needs nothing)
```

`tests/test_scan.py` (38 tests) checks each rule on an inline example, the negative cases, the CLI exit codes and
output, `--help` and `--version`, missing paths, notebook cells, and the module entry point.

`tests/eval_injected.py` is a script (not a test) that reproduces the baseline numbers in EVAL.md.

## Limitations

- Line-based regular expressions. A leak that spans several lines, or that uses a different idiom, is missed.
  For example, `shift(-h)` with a variable is not flagged (only a literal digit is); a join done by position after
  `dropna()` is not flagged at all.
- Some rules match correct code as well (for example, a forward fill of a value that was already known, or a
  stop-loss check that is correctly ordered first). Their hits must be read in context.
- Rule 5 matches any line that contains both a "test" word and a `max(` call, including split and timing code.
- It does not know the data: it cannot tell whether a value was available at the decision time.

## Scope

The checklist was written for MetaTrader 5, exchange and backtesting code, and machine-learning labelling. The
rules are generic text patterns and are not tied to any broker or data source.
