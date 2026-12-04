"""Run the collector's two offline check scripts under pytest.

Both scripts refuse any root whose path does not contain 'agent_tests', so each run gets a fresh scratch folder of
that name under pytest's tmp_path. Neither script makes a network request.
"""
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent


@pytest.mark.parametrize("script", ["test_ticks_offline.py", "test_runner_offline.py"])
def test_offline_script_passes(script, tmp_path):
    root = tmp_path / "agent_tests" / Path(script).stem
    proc = subprocess.run([sys.executable, str(HERE / script), "--root", str(root)],
                          capture_output=True, text=True, timeout=300)
    assert proc.returncode == 0, f"{script} failed:\n{proc.stdout[-4000:]}\n{proc.stderr[-4000:]}"
    assert proc.stdout.rstrip().endswith("PASS")
