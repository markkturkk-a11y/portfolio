# Evidence, and how to check it

[Back to the main page](../README.md)

A pre-registered study is only as good as its proof that the rules came before the data. This page lists what
backs each claim, what is self-attested, and how to check it without trusting me.

## Order of events

| Study | Rules committed (UTC) | Data download began (UTC) | Gap | Ran | SHA-256 of the protocol, at the freeze and today |
|---|---|---|---|---|---|
| Benchmark run 1: SPY, QQQ, S&P 500 1962–1993 | 30 Oct 2026, 23:13:31 ([`PROTOCOL.md`](../bench/PROTOCOL.md)) | 23:13:34; the files used come from a second download at 23:14:00 ([`SNAPSHOT.json`](../bench/SNAPSHOT.json)) | 29 s to the data used | once, 31 Oct 00:04 to 03:35 ([`run1.log`](../bench/results/run1/run1.log)) | `622b776e465827dc77153fa765f20d5bae2f30aae49f660cfde67ea24377192b` |
| Benchmark run 2: Nikkei 225, DAX, FTSE 100 | 13 Nov 2026, 22:26:55 ([`PROTOCOL_run2.md`](../bench/PROTOCOL_run2.md)) | 22:27:34; snapshot time 22:27:35 ([`SNAPSHOT_run2.json`](../bench/SNAPSHOT_run2.json)) | 39 to 40 s | once, 28 minutes ([`RUN2.md`](../bench/RUN2.md)) | `80c7be923e3dd26834fc22a909fcb8a55e5598b402202a30ab431a12f42d4ec4` |
| Café (UCI Bike Sharing) | 29 Nov 2026, 21:49:29 ([`PREREG_2026-11-30.md`](../generalize/PREREG_2026-11-30.md)) | already seen in a smoke run before the freeze; downloaded again at 22:00:33 with the same hash ([`SNAPSHOT.json`](../generalize/results/SNAPSHOT.json)) | none: the data came first | once ([`RESULTS.md`](../generalize/RESULTS.md)) | `92ddfc4a501b09922bef4b0ed73b808b4707d622a6e489312d5b9ebae45391da` |
| Online shop (UCI Online Retail II) | the same protocol and commit | first download 22:00:39 ([`SNAPSHOT.json`](../generalize/results/SNAPSHOT.json)) | 11 min | once; it stopped with an error in R3, and after a fix R3 and the shop power curve were run (deviation 3 in [`RESULTS.md`](../generalize/RESULTS.md)) | the same as the café |

The commit times come from the private research repository. The protocol commits are `d42c29d` (run 1),
`2256d1a` (run 2) and `d04b187` (café and shop). Only run 2 also has an outside timestamp: the push that carried its
protocol started a GitHub Actions run at 22:27:16 UTC, recorded in that repository's Actions history. Commit hashes
and timestamps of the private history are available on request.

## What I disclosed against myself

- Four minutes before the run 1 freeze, a probe checked that the Yahoo API answered (five days of SPY, no
  statistics). After the freeze, the fetcher was patched to include 1962–1969 and the data downloaded a second
  time, 25 seconds after the first ([deviations D1 and R10](../bench/DEVIATIONS.md)).
- Development had used an S&P 500 CFD covering 2020–2026, so SPY after 2020 was not fully unseen
  ([R9](../bench/DEVIATIONS.md)).
- The protocol for run 1 pre-registered a Dealing Range flag that development had already shown to look ahead
  ([R11](../bench/DEVIATIONS.md)).
- The frozen statistic for reversal turned out to lean toward finding it, by about +0.022 in IC at the 5-day
  horizon under the null (+0.053 at 20 days) ([S1](../bench/DEVIATIONS.md)). An AI review found it after run 2;
  no frozen verdict was changed.
- `results/run1/REPORT.md` was kept exactly as the frozen code generated it. Corrections live in the errata of
  [`RUN.md`](../bench/RUN.md), not in the report.
- The café data had been downloaded and explored in a smoke run before the café protocol was committed. The
  outcome, the form of the positive control, the embargo (7) and the block length (14) were chosen after that run
  (protocol §0.1, and deviation 8 in [`RESULTS.md`](../generalize/RESULTS.md)). The shop data was unseen until
  its first download.
- The shop run stopped with an error in R3, before its power curve had started. The fix, dropping columns with
  zero variance, was made after seeing the error; then R3 ran again and the power curve ran for the first time
  (deviation 3 in [`RESULTS.md`](../generalize/RESULTS.md)).

## Check it yourself

1. Recompute a headline number by hand. In [`h3.csv`](../bench/results/run1/run_dr_struct/h3.csv), row
   `H3,SPY,flip,b`: 14 of 80 flips with displacement held, against 21 of 179 without. (14/80) / (21/179) = 1.49.
2. Hash the protocols and compare them with the table above: `shasum -a 256 bench/PROTOCOL*.md generalize/PREREG*.md`.
3. Run the tests: see [Reproduce](../README.md#reproduce). The CI badge on the main page shows the latest run.
4. Download the public data and compare its hashes with the snapshot files. Yahoo sometimes revises old prices,
   so small differences can be honest.
5. Ask for the commit hashes and timestamps of the private history, and compare them with the times above.

## Changes made for publication

Files were copied from the private repository (commit `de37f85`) into a new git history. Written for this copy:
the root `README.md` (it replaces the private one), `LICENSE`, this `docs/` folder with its figures,
`bench/README.md`, `bench/requirements.txt`, `dr/README.md` and `generalize/README.md`. The figure script
`docs/figures/make_figures.py` is adapted from one in an older site folder that is not copied. `.gitignore` and
the CI workflow were rewritten; CI also installs CatBoost for the Decision Lab tests. A file-by-file comparison of
the two trees shows these changes to copied files, and no others:

- Absolute paths that contained a user name (a Windows home folder and a server home folder) were replaced with
  `<repo>` and `<home>` in the run log `run1.log`, in `run_feature_lab/summary.json`, in the follow-up reports `F1.md`, `F2.md`, `F3.md` and `f3_test_counts.json`, in
  `bench/results/followups/DEVIATIONS_followups.md` and in the follow-up pre-registration
  `bench/post/PREREG_followups_2026-11-30.md` (line 15). That pre-registration therefore no longer matches commit
  `5c54a9e` byte for byte: its SHA-256 there begins `358cc3d0`, here `d7376468`. No number was changed.
- `run1.log` also had its line endings normalised to LF. Six progress lines that ended in a bare carriage return
  now sit on lines of their own.
- `bench/run1.sh`: the default Chronos-2 interpreter is `python` instead of a path on my machine.
- `bench/RUN.md`: the machine row says the computer was shared with demo trading bots running in real time;
  it said "live trading processes", which could be read as trading with real money.
- `bench/results/followups/DEVIATIONS_followups.md`: besides the path, entry V5 no longer quotes a private
  planning note and has a bracketed note about the path replacement. In section 4, a sentence that named that
  planning note now speaks of the site's earlier wording.
- `dr/drlib/dr_entry.py`: the entry model built on the Dealing Range (classes `Entry` and `Result`, functions
  `htf_direction`, `compute_entries` and `run`, and the type alias `Bias`) was removed, because trading rules stay
  private. The module docstring was rewritten, and a reference to an unpublished rules file was dropped from the
  docstring of `compute_dealing_ranges`. The benchmark never called the removed code, and every definition that
  remains is unchanged. The docstring of `dr/drfast.py` still mentions `htf_direction`; that file is kept exactly
  as the benchmark ran it.
- `dr/drlib/dr_structure.py`: Russian comments were translated into English; the code is unchanged.
- `packages/deal_lab/docs/DESIGN.md`: the author line names me; a link to a private spec was replaced by the
  spec's date; `FEATURES.md` is marked as a private log; one Russian quote was translated. The per-dataset feature
  verdicts copied from that private log were removed: the summary in §1 became one sentence about the development
  screening; §8.2 and §8.3 lost their per-dataset columns, and their notes no longer say which dataset passed;
  §8.4 keeps its conclusion without the verdict counts (its candidate count now reads 106, as in §1); in §8.5 the
  verdict letters became words.
- `packages/deal_lab/README.md`, `packages/feature_lab/README.md`, `packages/leakcheck/README.md`: new titles and
  short introductions. In the Decision Lab README, three figures from development are labelled as such and the
  archive audit now says 115 runs. In the leakcheck README the rule count was corrected to nine rule ids, and the
  heading above the rule table changed to match.
- Package metadata: `pyproject.toml` of the three packages and the `author` field in the `META` of 69 Feature Lab
  features name me; `feature_lab` also gained a description, its dependencies and a licence field, and `leakcheck`
  a licence field; `packages/deal_lab/LICENSE` names the copyright holder.
- Three Feature Lab features (`trend_state_livermore.py`, `ema_slope_pct.py`, `dist_to_confirmed_swing_high_pips.py`)
  no longer cite a private strategy file in their docstrings. Their code is unchanged.
- `generalize/PAPER.md`: links to the research site were made absolute. In `generalize/PAPER.md` and
  `generalize/RESULTS.md`, one sentence about the café rule was corrected. It said warm days were not better by
  enough to pay for the shift on average, while the two-year average was +25 per decision; it now says the extra
  customers did not reliably pay for the shift.

Left out of this copy:

- `packages/feature_lab/FEATURES.md`, the development log of feature verdicts on broker data. It is cited by name
  in `packages/deal_lab/docs/DESIGN.md`. The counts it rests on are summarised in
  [`packages/feature_lab/README.md`](../packages/feature_lab/README.md) (Development record); they cannot be
  reproduced from this repository.
- The research site. Its pages are published at https://markklementev01.vercel.app and are not copied here,
  and neither are their build sources.
- The second study, on one-second market data: its folder and the four files of its post-hoc error table
  (`bench/post/error_prices_m1t.py` and its outputs in `bench/results/run1/post/error_prices/`).
- Internal planning notes, an allow-list for the old secret scan, and a note about the licence.
- The run 2 log (`bench/results/run2/run2.log`) and the leakcheck scanner hit lists (`run_bugs/scanner.csv` in
  run 1 and run 2) are not published. [`bench/RUN2.md`](../bench/RUN2.md) and
  [`packages/leakcheck/EVAL.md`](../packages/leakcheck/EVAL.md) summarise them. `bench/tests/test_error_prices.py`,
  which re-reads that hit list, skips when it is absent, and `.gitignore` keeps any new `scanner.csv` or `run2.log`
  out of the repository.

Kept as they were, on purpose:

- The three protocols in the table at the top. Some quote internal decision notes that are not published (for
  example "CHALLENGE2" in `bench/PROTOCOL_run2.md`); they stay byte-identical so that their hashes still match.
- Home-relative paths (`~/…`) and `D:\worker\…` paths, which contain no user name, in docstrings and records.
- Feature Lab's five Dealing Range features (the four `dr_*` files and `bars_since_dr_event.py`), because the
  frozen run 1 batch used them.

## Changes after publication (December 2026)

Tooling was added so that a reader can rerun the headlines. No frozen result file, protocol or default behaviour
changed:

- `bench/run_bugs.py` gained an opt-in `--skip-i7` flag that writes to `run_bugs_no_i7/`; without the flag the run
  is unchanged. `bench/run_common.py`'s `parse_args` gained an optional `configure=` hook for that flag. The other
  runners are byte-identical to the private copy.
- New files: `Makefile`, `bench/compare_results.py` (cell-by-cell comparison with a tolerance),
  `bench/requirements-run1.txt` (the exact library versions from `RUN.md`), `notebooks/start_here.ipynb`, and
  `docs/figures/data/commit_history_weekly.csv` with its figure.
- Decision Lab: two calls to the deprecated pandas `dayofweek` became `day_of_week` (same values), and the
  quickstart runs on four synthetic markets instead of one ([`CHANGELOG.md`](../packages/deal_lab/CHANGELOG.md)).
- Feature Lab: a `featurecheck demo` command on bundled synthetic data, a `--data-root` option, and one-line
  errors for missing data. The verdict logic is unchanged.
- leakcheck 0.2.0: `--help`, `--version`, exit code 2 for a missing path, and notebooks scanned cell by cell. The ten
  patterns are unchanged ([`CHANGELOG.md`](../packages/leakcheck/CHANGELOG.md)).
- `generalize/run_generalize.py` and `generalize/fetch_data.py` parse their arguments with argparse. A `--dry`
  rerun reproduced every committed café decision row.
- Unused imports were removed in a few package and study files; CI gained a ruff job.
