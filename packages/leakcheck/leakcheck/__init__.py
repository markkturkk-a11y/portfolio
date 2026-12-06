"""leakcheck: heuristic scanner for look-ahead and overfitting patterns in trading code.

See README.md for the rules and docs/CHECKLIST.md for the checklist behind them.
"""
from .scan import EXT, RULES, Hit, iter_files, main, scan_file, scan_paths

__version__ = "0.2.0"

__all__ = ["EXT", "RULES", "Hit", "iter_files", "main", "scan_file", "scan_paths", "__version__"]
