#!/usr/bin/env bash
# The single pre-registered run2 (PROTOCOL_run2.md section 3). Heavy steps one at a time. Log: bench/results/run2/run2.log
set -u
cd "$(dirname "$0")/.."
PY=.venv/Scripts/python.exe
mkdir -p bench/results/run2; LOG=bench/results/run2/run2.log
step() { echo "$(date '+%F %T') START $1" >> "$LOG"; shift; "$@" >> "$LOG" 2>&1; echo "$(date '+%F %T') END rc=$?" >> "$LOG"; }
echo "$(date '+%F %T') run2 at $(git rev-parse HEAD) $(git describe --tags --always)" >> "$LOG"
step dr_struct $PY bench/lowprio.py bench/run_dr_struct.py --run run2
step ml        $PY bench/lowprio.py bench/run_ml.py        --run run2
step bugs      $PY bench/lowprio.py bench/run_bugs.py      --run run2
step report    $PY bench/report_run2.py --run run2
echo "$(date '+%F %T') RUN2 DONE" >> "$LOG"
