#!/usr/bin/env python3
"""Print experiment summary table to stdout and update SUMMARY.md."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from algotrading.experiment.summary import generate_summary
from algotrading.experiment.registry import EXPERIMENTS_DIR


def main():
    md = generate_summary(output_path=EXPERIMENTS_DIR / "SUMMARY.md")
    print(md)


if __name__ == "__main__":
    main()
