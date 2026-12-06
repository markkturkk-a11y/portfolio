#!/usr/bin/env python3
"""CLI entry point for running experiments.

Usage:
    python scripts/run_experiment.py configs/default.yaml "Baseline multi-TF strategy"
    python scripts/run_experiment.py configs/rr_3.0.yaml "Test RR=3.0"
"""

import sys
from pathlib import Path

# Add src to path so we can import algotrading
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from algotrading.experiment.runner import run_experiment


def main():
    if len(sys.argv) < 3:
        print("Usage: python scripts/run_experiment.py <config.yaml> <hypothesis>")
        sys.exit(1)

    config_path = sys.argv[1]
    hypothesis = sys.argv[2]

    run_experiment(config_path, hypothesis)


if __name__ == "__main__":
    main()
