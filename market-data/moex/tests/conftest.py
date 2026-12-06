"""pytest configuration for the Moscow Exchange collector's tests.

The files named test_*.py here are plain scripts with their own main() and exit code (0 = pass). Most of them call
the live exchange API, need the paid AlgoPack token, read a local mirror of the FTP archive or exercise the Windows
event loop, and their functions take arguments that are not pytest fixtures. pytest therefore does not collect them;
they are run by hand as `python market-data/moex/tests/<file> --root <scratch dir under agent_tests>`.

test_offline_scripts.py is the one pytest module: it runs the two offline scripts as subprocesses, so
`python -m pytest market-data/moex/tests` works from a clean checkout and is what CI runs.
"""
from pathlib import Path

_HERE = Path(__file__).resolve().parent
collect_ignore = sorted(p.name for p in _HERE.glob("test_*.py") if p.name != "test_offline_scripts.py")
