#!/usr/bin/env bash
# The single pre-registered run (PROTOCOL section 10). Heavy steps one at a time. Log: bench/results/run1/run1.log
set -u
cd "$(dirname "$0")/.."
PY=.venv/Scripts/python.exe
PYC=${BENCH_CHRONOS_PY:-python}   # set BENCH_CHRONOS_PY to the Python of the Chronos-2 environment (run1 used a separate venv)
mkdir -p bench/results/run1; LOG=bench/results/run1/run1.log
step() { echo "$(date '+%F %T') START $1" >> "$LOG"; shift; "$@" >> "$LOG" 2>&1; echo "$(date '+%F %T') END rc=$?" >> "$LOG"; }
echo "$(date '+%F %T') run1 at $(git rev-parse HEAD) $(git describe --tags --always)" >> "$LOG"
step dr_struct   $PY  bench/lowprio.py bench/run_dr_struct.py   --run run1
step chronos     $PYC bench/lowprio.py bench/run_chronos.py     --run run1
step ml          $PY  bench/lowprio.py bench/run_ml.py          --run run1
step bugs        $PY  bench/lowprio.py bench/run_bugs.py        --run run1
step deal_lab    $PY  bench/lowprio.py bench/run_deal_lab.py    --run run1
step feature_lab $PY  bench/lowprio.py bench/run_feature_lab.py --run run1
step report      $PY  bench/report.py --run run1
echo "$(date '+%F %T') RUN1 DONE" >> "$LOG"
