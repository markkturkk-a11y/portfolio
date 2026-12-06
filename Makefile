# One-command entry points. Run from the root of a git checkout: verify and figures compare against the
# committed files with git. Python 3.11 or 3.12 (the versions CI tests), in a fresh virtual environment; set PY
# to use another interpreter (make test PY=python3.12).
#
#   make install      install the three packages, the benchmark requirements and ruff (editable)
#   make test         every pytest suite and the secret scan CI runs (lint: make lint)
#   make lint         ruff, as in CI
#   make verify       download the public prices and reproduce the Dealing Range (H3) headline
#   make verify-bugs  rerun the bug-injection benchmark without I7 and check the IC 0.014 -> 0.463 headline
#   make figures      redraw docs/figures from committed results and fail if any PNG changed

PY ?= python3
RUFF_ARGS = --select F,E9,B --extend-exclude packages/feature_lab/features

.PHONY: help install test lint verify verify-bugs figures

help:
	@sed -n '1,10p' Makefile

install:
	$(PY) -m pip install -r bench/requirements.txt -e packages/leakcheck -e packages/feature_lab -e packages/deal_lab ruff==0.17.6

test:
	$(PY) -m pytest packages/leakcheck/tests -q
	$(PY) -m pytest packages/feature_lab/tests -q
	$(PY) -m pytest packages/deal_lab/tests -q
	$(PY) -m pytest bench/tests -q
	$(PY) -m pytest generalize/test_adapter.py -q
	$(PY) -m pytest tools/tests -q
	$(PY) tools/secret_scan.py --root .

lint:
	ruff check $(RUFF_ARGS) packages tools generalize

# Public daily prices from Yahoo Finance (no key), written to bench/data/ (gitignored).
bench/data/SNAPSHOT.json:
	$(PY) bench/fetch_yahoo.py

# H3 counts Dealing Range flips, so it reproduces exactly even when Yahoo has revised old prices a little.
# A rerun can change the last binary digit of some p-values, and git diff lists those files; compare_results.py
# then checks every cell against the committed file with a 1e-9 tolerance, and verify_key_numbers.py checks
# each published number. Restore the committed files afterwards with: git checkout -- bench/results
verify: bench/data/SNAPSHOT.json
	$(PY) bench/run_dr_struct.py --run run1
	git diff --stat bench/results
	$(PY) bench/compare_results.py bench/results/run1/run_dr_struct/h3.csv git:HEAD:bench/results/run1/run_dr_struct/h3.csv \
	  --show table=H3,asset=SPY,kind=flip --cols asset,definition,n_with,k_with,n_without,k_without,ratio
	$(PY) bench/verify_key_numbers.py

# I7 needs run_ml's prediction files, which are not committed, so it is skipped. Everything else is rerun
# into bench/results/run1/run_bugs_no_i7/ (gitignored). Model outputs move slightly with revised Yahoo
# prices, hence the looser tolerance (relative 2e-3, absolute 1e-6).
verify-bugs: bench/data/SNAPSHOT.json
	$(PY) bench/run_bugs.py --run run1 --skip-i7 > /dev/null
	$(PY) bench/compare_results.py bench/results/run1/run_bugs_no_i7/bugs.csv bench/results/run1/run_bugs/bugs.csv \
	  --drop bug=I7 --rtol 2e-3 --atol 1e-6 --show bug=I3,asset=SPY --cols bug,asset,version,ic_mean,sharpe_ann

figures:
	$(PY) docs/figures/make_figures.py
	git diff --exit-code --stat docs/figures
