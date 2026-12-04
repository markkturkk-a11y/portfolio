"""F3: bench/verify_key_numbers.py passes on the committed result files and fails on a tampered copy."""
import csv
import subprocess
import sys
from pathlib import Path

from bench import verify_key_numbers as V

ROOT = Path(__file__).resolve().parents[2]


def test_verifier_passes_on_committed_files():
    p = subprocess.run([sys.executable, "-I", str(ROOT / "bench" / "verify_key_numbers.py")],
                       capture_output=True, text=True)
    assert p.returncode == 0, p.stdout + p.stderr
    assert "0 mismatch(es)" in p.stdout and "FAIL" not in p.stdout


def test_verifier_catches_a_changed_count(tmp_path, monkeypatch):
    src = V.FILES["h3_run1"]
    with open(src, newline="", encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    for r in rows:
        if (r["table"], r["asset"], r["kind"], r["definition"], r["group"]) == ("H3", "SPY", "flip", "b", "ALL"):
            r["k_with"] = "15.0"                      # 14 -> 15: ratio 1.60 instead of 1.49
    dst = tmp_path / "h3.csv"
    with open(dst, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    monkeypatch.setitem(V.FILES, "h3_run1", dst)
    monkeypatch.setattr(V, "results", [])
    V.main()
    fails = [line for ok, line in V.results if not ok]
    assert any("SPY flag (b) ratio from counts" in f for f in fails)
    assert any("SPY flag (b) counts" in f for f in fails)
