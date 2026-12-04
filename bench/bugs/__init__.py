"""Injected bugs for PROTOCOL.md section 8 (hypothesis H7). Each module i<k>_*.py holds the BUGGY version of one clean
step, written the way the bug appears in real code, so that the leakcheck scanner can be run on it. The clean versions
live in bench/run_bugs.py. Nothing here reads data; the runner passes arrays and frames in."""
