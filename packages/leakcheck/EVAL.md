# leakcheck: baseline evaluation (v0.1.0)

[Back to leakcheck](README.md)

**Status: baseline on a small set.** Eight injected-bug files and one clean code base of about 3.4k lines.
These numbers describe the rules as they are now, on these files only. They are not a measure of general
performance. New rules must be evaluated on a separate held-out set of real audited code, and must not be
tuned on the eight files below.

Setup:

- Rules: the ten patterns of `leakcheck/scan.py`, copied unchanged from the scanner in the
  trading-leakage-check skill (`scan.py`, checked for identical patterns and flags on 2026-10-31). No rule was
  added, removed or tuned for this evaluation.
- Where the patterns came from: trading-leakage-check is a Claude Code skill in my private research repository,
  committed on 19 October 2026 with the AI coding assistant as co-author. Its checklist describes seven errors that
  an audit of that repository had found on 18 October 2026. I did not write the patterns by hand; I packaged them
  as leakcheck and evaluated them here.
- Bug set: `bench/bugs/i1..i8` (read-only). Each file holds the buggy version of one step; its docstring names the
  bug (I1..I8) and the audit origin.
- Clean set: `bench/lib/*.py` and `bench/run_*.py`, including `bench/run_bugs.py` (its clean versions of the same steps).
- Reproduce: `python tests/eval_injected.py` from `packages/leakcheck`.

## 1. Injected-bug files

Detected = at least one hit on a line inside the buggy function.

| Bug | File | Detected | Rule that fired inside the function |
|---|---|---|---|
| I1 dropna then positional join | `bench/bugs/i1_dropna_positional.py` | no | - |
| I2 features of the next bar (`shift(-1)`) | `bench/bugs/i2_forming_bar.py` | yes | 4 future shift |
| I3 higher timeframe from the unfinished week | `bench/bugs/i3_htf_unfinished_week.py` | no | - |
| I4 external series one day late (`shift(-1)`) | `bench/bugs/i4_external_one_day_late.py` | yes | 4 future shift |
| I5 scaler fitted on the full sample | `bench/bugs/i5_global_scaler.py` | no | - |
| I6 optimistic intrabar order (TP checked first) | `bench/bugs/i6_optimistic_intrabar.py` | yes | 6 SL/TP inside bar (lines 28, 32) |
| I7 hold-out used for selection (`idxmax` on test) | `bench/bugs/i7_holdout_selection.py` | yes | 5 selection on test |
| I8 Sharpe from yearly totals | `bench/bugs/i8_yearly_sharpe.py` | no | - |

**Recall = 4 / 8 = 0.50.**

Notes on the bug set:

- I8 is not a bug in the usual sense. Its docstring says the formula has no scale error in expectation; the
  error in the audit was a labelling error that this function does not reproduce. Excluding I8 gives 4 / 7 = 0.57.
- I5 has no named incident in the audit; it is a generic leak that the rules cannot see.
- The four misses are structural: no existing rule describes these patterns.
  - I1 (positional join after `dropna()`) and I5 (fit before the split) depend on what the data means and on
    the order of operations, not on a token.
  - I3 (`searchsorted` into the weekly table) is correct-looking code; the leak is which week is selected.
  - I8 is not a leak in the expected-value sense (see above).
- The rules that fired are the rules that match tokens the bug happens to contain: `shift(-1)` for I2 and I4,
  `idxmax` next to a test name for I7, and the comparison `hi[j] >= tp_px` for I6. A variant that uses
  `shift(-h)` with a variable is missed (checked: `f.shift(-h)` is not flagged, `f.shift(-1)` is).

## 2. Clean code (false positives)

Every hit below was read in context and judged **not a leak**. Count: 8 hits in 3446 lines.

*Rerun on 4 December 2026 on the public tree (leakcheck 0.2.0, same patterns): the same 8 hits on the same code,
in 3,482 lines (2.30 per 1000). The line total and some line numbers differ from the original table:
`features.py` 118 and 120, `run_bugs.py` 174 and 177. The files changed after the evaluation commit: `run_bugs.py`
had 544 lines when this table was written, 549 in the version copied to this repository, and 562 after the opt-in
`--skip-i7` flag was added in December 2026. The table keeps the line numbers of the original evaluation.*

| File | Line | Rule | Verdict |
|---|---|---|---|
| `bench/lib/features.py` | 116 | 4 HTF alignment | Not a leak. Forward fill of the position of the last event, so each row only sees past events. The function docstring states causality, and `truncation_check` tests it. |
| `bench/lib/features.py` | 118 | 4 HTF alignment | Not a leak. Forward fill of the displacement flag, which is computed only from bars up to the current row (see the causality notes in the same docstring). |
| `bench/run_bugs.py` | 170 | 6 SL/TP inside bar | Not a leak. This is the clean barrier simulation: the stop is checked first, so a bar that touches both levels counts as a stop. The rule fires because the pattern is the same as in the buggy version. |
| `bench/run_bugs.py` | 173 | 6 SL/TP inside bar | Same as line 170 (take-profit check, after the stop). |
| `bench/run_chronos.py` | 122 | 5 selection on test | Not a leak. A walk-forward split call (`first_test_year` and `max(rc.HORIZONS)`); no choice is made on the test data. |
| `bench/run_chronos.py` | 178 | 5 selection on test | Not a leak. Timing metric (`sec_per_test_row`) with `max(...)`. |
| `bench/run_chronos.py` | 227 | 5 selection on test | Not a leak. Same timing metric as line 178. |
| `bench/run_ml.py` | 162 | 5 selection on test | Not a leak. Split helper call with `max(rc.HORIZONS)`. |

**Hits per 1000 lines on clean code = 8 / 3446 × 1000 = 2.32** (all 8 judged false positives).

Caveats for the clean-code figure:

- Rules 4 "future shift" and 7 "filled-only sample" have zero hits on the clean set. The clean set contains no
  literal `shift(-k)`, so the false-positive rate of those rules is untested here.
- Rule 5 fires on any line with a "test" word followed by `max(`, which is why the timing and split lines match.
- Rule 6 cannot tell the order of checks, so it matches the correct clean barrier code as well as the buggy one.
  Its hits on clean code are the same pattern as its hits on the bug file.
- The eight bug files were written by the same project and are idealised versions of the bugs. Real code is messier,
  so recall on real audited code is expected to be different.

## 3. Summary

| Metric | Value |
|---|---|
| Recall on injected bugs | 4 / 8 = 0.50 (4 / 7 without I8) |
| Hits per 1000 lines, clean code | 2.32 (8 hits, all judged false positives) |
| Bugs no rule can see | I1, I3, I5 (and I8, which is not a bug in expectation) |

## 4. What this does and does not show

- It shows that the checklist-derived rules catch the bugs that leave a token-level trace (future shift, idxmax
  on test data, the TP/SL comparison), and that the rules are noisy enough on clean code that every hit still needs reading.
- It does not show a precision or recall estimate. Eight planted cases and one code base are too few; the 2.32 figure is
  a density on one repository.
- Next step: a held-out set of real audited code, labelled before any rule is changed. Any new rule (for example
  for `shift(-h)`, or for a positional join after `dropna()`) should be judged on that set, not on these files.
