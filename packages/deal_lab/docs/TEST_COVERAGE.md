# Test coverage of the specification

The spec (§7, DESIGN.md) requires 19 numbered tests. The table below maps them
to the implementation. Update on every change to the test set.

| # | Spec requirement | Implementation | Status |
|---|---|---|---|
| 1a | Symmetric barriers → P=0.5 for any H | `test_labeller.py::test_symmetric_barriers_are_fair_on_a_driftless_walk`, `test_instrument.py::test_symmetric_null_base_rate_is_fair` | ✅ |
| 1b | Asymmetric → converges to b/(a+b) | `test_labeller_extended.py::test_asymmetric_barriers_converge_to_gamblers_ruin` | ✅ |
| 2 | Monotone path → known first-touch index | `test_labeller.py::test_monotone_path_gives_known_first_touch` | ✅ |
| 3 | Mirror symmetry t_up/t_dn | `test_labeller.py::test_mirror_symmetry` | ✅ |
| 4 | Ambiguous rows are censored, not guessed | `test_labeller.py::test_ambiguous_rows_are_censored_not_guessed` | ✅ |
| 5 | Purge/embargo: property test over random boundaries | `test_validation_stats.py::test_no_training_label_reaches_the_test_window` | ✅ |
| 6 | Feature causality | `test_feature_causality.py` — both sets + positive control of the checker itself | ✅ |
| 7 | Zero features → ΔLL exactly 0; noise features → ≈0 | `test_instrument.py::test_zero_features_gives_exactly_zero_dLL`, `::test_pure_noise_features_do_not_manufacture_edge` | ✅ |
| 8 | Null distribution of ΔLL centred at ≤0 | `test_instrument.py::test_dLL_null_distribution_centres_at_or_below_zero` | ✅ |
| 9 | Overlap weights on a hand-worked example | `test_validation_stats.py::test_average_uniqueness_hand_case`, `::test_average_uniqueness_no_overlap_is_uniform` | ✅ |
| 10 | Block bootstrap coverage ≈ 95% | `test_validation_stats.py::test_block_bootstrap_coverage_on_ar1_null` | ✅ |
| 11 | P(TP)+P(SL)+P(none)=1 | `test_labeller.py::test_probabilities_partition` | ✅ |
| 12 | Determinism with a fixed seed | `test_labeller.py::test_determinism` | ✅ |
| 13 | P(resolve) table transfers OOS | `test_labeller_extended.py::test_resolve_table_transfers_oos_on_stationary_market` | ✅ |
| 14 | ATR scaling is comparable across terciles | `test_labeller_extended.py::test_atr_scaling_across_volatility_terciles` | ✅ on synthetic data; the property **fails on real data** for all three symbols (DESIGN.md §7, "Measured, and REFUTED") |
| 15 | Horizon counted in the bar calendar, not minutes | `test_labeller.py::test_horizon_uses_the_bar_calendar_not_minute_arithmetic` | ✅ |
| 16 | Path hygiene: duplicates, aggregation, gaps | `test_labeller_extended.py::test_duplicate_path_bars_are_dropped`, `::test_entry_bars_reproduce_from_path_aggregation`, `::test_gaps_stay_gaps` | ✅ |
| 17 | Executable entry: fill = next open | `test_labeller.py::test_entry_is_the_next_path_bar_open_not_close_t` | ✅ |
| 18 | Hold-out lock in code | `test_holdout.py` — 5 tests: refusal before pre-registration, opening after it, single use, fixed boundary, persistence of the lock | ✅ |
| 19 | Train-only artifacts | `test_validation_stats.py::test_artifacts_are_invariant_to_test_fold_permutation` | ✅ |

## Beyond the spec

Tests that §7 did not require, but that close the channels found during
the research:

| Test | What it covers |
|---|---|
| `test_instrument.py::test_rolling_offset_is_causal` | the drift control does not peek into the future |
| `test_instrument.py::test_rolling_offset_tracks_a_moving_base_rate` | the drift control actually moves |
| `test_controls.py::test_control_with_zero_features_still_gives_zero_dLL` | the control does not create ΔLL on its own |
| `test_controls.py::test_control_absorbs_an_effect_that_runs_through_it` | the control absorbs what runs through it |
| `test_feature_causality.py::test_prover_actually_catches_a_leak` | the causality checker itself can fail |

## Version 1.1: tests for the 2026-10-18 audit findings

| Finding | Tests |
|---|---|
| The entry bar was treated as hourly (h4/d1 entered inside the bar) | `test_timeframes.py` — entry at close for m15/h1/h4/d1, reproduction of h4 from the audit, close ≤ open of the next bar, bar length = mode of the step, tables with bar length are saved and read, old tables are read with a warning, Study takes the length from Dataset |
| int16 lost late touches on long paths | `test_timeframes.py::test_long_paths_get_int32_tables_and_keep_late_touches`, `::test_short_paths_keep_int16_tables` |
| Naive time was silently treated as UTC; open/close stamp not specified | `test_data_contract.py` — refusal without `tz`, zone conversion to UTC, mixed offsets, epochs in s/ms/ns, `stamp="close"`, detection of different frame stamping, wrong bar length, NaN → gap, hash does not depend on time precision |
| Hold-out boundary was separate for each symbol; hash was not checked; hold-out could be opened any number of times | `test_holdout.py` — shared boundary, boundary for a symbol added later, refusal before slicing, refusal when history changed, appended bars allowed, single opening with a record in the lock |
| `phase0()` without calibration; BH was not applied; tickers instead of directions | `test_study_gates.py` — refusal without calibration, UNCALIBRATED, `verdict()` measures correlation itself, PASS requires FDR, PASS rule, BH by families, calibration before slicing — refusal |
| Null from 24/7 synthetic data, 8 runs; detection not by the PASS rule | `test_calibration.py` — sign-flip keeps the calendar, move sizes and frame consistency; null is honest across seeds; effect is injected; calibration on data reads zero and finds the effect; amplitude — synthetic on the calendar; Study calibrates the research slice; calibration by symbol |
| CatBoost chose trees on the test fold | `test_ev_and_models.py::test_catboost_does_not_choose_trees_on_the_test_fold` |
| Purge in `select_lambda` counted rows, not bars | `test_ev_and_models.py::test_select_lambda_purges_bars_not_rows` |
| Anchor of the amplitude target and weight scale taken from the whole sample | `test_ev_and_models.py::test_resolve_target_does_not_look_at_later_folds` (on 1.0 the same scenario shifted dLL of the first fold by 19%) |
| Stop was always exactly k·ATR; costs only for 3 symbols | `test_ev_and_models.py` — stop through a gap, ±k without gaps as before, `CostModel` for any symbol, built-in costs unchanged, slippage and carry, `run_ev_cell` with `costs=` |
| CLI: time contract and short errors | `test_cli.py` — bar length and frame check in `calendar`, naive CSV without `--tz` → exit code 2, `audit`, `--version` |
| Local time at the switch from daylight saving time | `test_data_contract.py::test_local_time_across_a_dst_fall_back_keeps_the_repeated_hour` |
| n_eff inflated under negative autocorrelation; coarse strategy fingerprint | `test_ev_and_models.py::test_negative_autocorrelation_never_inflates_the_sample`, `::test_trade_fingerprint_ignores_size_and_order` |

**Total: 101 tests** (40 original + 61 new), all 19 spec items covered.
Verified on Python 3.10 / numpy 1.24 / pandas 2.0 / scipy 1.10 and on
Python 3.12 / numpy 2.5 / pandas 3.0 / scipy 1.18 (+ CatBoost 1.2).

## Coverage limits

Honesty requires stating what the tests do NOT cover:

* **Test 13 in live mode** — here it is checked on stationary synthetic data;
  on real data the same check runs as a FRAGILE rule of the EV gate and
  is executed at runtime, not in the suite.
* **Quoted sensitivity (§3)** — bid/ask reconstruction is
  not implemented; labelling by mid remains a stated approximation (§11 of the spec,
  future work).
* **CatBoost/XGBoost arm** — tested only when the extra
  `[boost]` is installed; in the base distribution the path is not executed.
