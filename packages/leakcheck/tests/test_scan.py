"""Tests for leakcheck: one inline example per rule, plus scan_file, directory scans and the CLI."""
import os
import subprocess
import sys
from pathlib import Path

import pytest

from leakcheck import RULES, iter_files, main, scan_file, scan_paths

PKG_ROOT = Path(__file__).resolve().parents[1]

# (rule id, a line that must be flagged with that rule id)
POSITIVE = [
    ("1 forming bar", "rates = mt5.copy_rates_from_pos(sym, tf, 0, n)"),
    ("1 forming bar", "rates = mt5.copy_rates_range(sym, tf, t0, t1)"),
    ("2 pause in iterations", "        pause -= 1"),
    ("2 pause in iterations", "self.cooldown_bars -= 1"),
    ("3 MT5 time as UTC", 't = pd.to_datetime(rates["time"], unit="s", utc=True)'),
    ("3 wall clock vs bar time", "if age > datetime.utcnow() - start:"),
    ("3 wall clock vs bar time", "now = pd.Timestamp.now()"),
    ("4 HTF alignment", 'htf = m1.resample("1h").agg(AGG)'),
    ("4 HTF alignment", "m1 = pd.merge_asof(m1, htf, left_index=True, right_index=True)"),
    ("4 HTF alignment", "x = htf.reindex(m1.index).ffill()"),
    ("4 future shift", "aligned = features.shift(-1)"),
    ("4 future shift", "s = s.rolling(20, center=True).mean()"),
    ("4 future shift", "s = s.bfill()"),
    ("5 selection on test", "best = test_sharpe.idxmax()"),
    ("5 selection on test", "thr = holdout_scores.argmax()"),
    ("6 SL/TP inside bar", "if hi[j] >= tp_px:"),
    ("6 SL/TP inside bar", "if low <= stop_price:"),
    ("7 filled-only sample", "sample = trades[trades.filled == True]"),
    ("7 filled-only sample", "rows = df[df.is_fill]"),
]

# Lines that must not be flagged.
NEGATIVE = [
    "rates = mt5.copy_rates_from_pos(sym, tf, 1, n)",
    "features = features.shift(1)",
    "total = total - 1",
    "x = np.where(high > 0, 1, 0)",
    "best_params = grid.best_params_",
    "s = s.ffill_limit",
]


@pytest.mark.parametrize("rule, line", POSITIVE)
def test_each_rule_flags_its_example(tmp_path, rule, line):
    f = tmp_path / "example.py"
    f.write_text(line + "\n", encoding="utf8")
    hits = scan_file(f)
    assert [h.rule for h in hits] == [rule], hits


@pytest.mark.parametrize("line", NEGATIVE)
def test_safe_lines_are_not_flagged(tmp_path, line):
    f = tmp_path / "safe.py"
    f.write_text(line + "\n", encoding="utf8")
    assert scan_file(f) == []


def test_every_rule_id_has_a_positive_example():
    covered = {rule for rule, _ in POSITIVE}
    assert covered == {name for name, _ in RULES}
    assert len({name.split()[0] for name in covered}) == 7  # seven checklist sections


def test_comment_lines_are_skipped(tmp_path):
    f = tmp_path / "c.py"
    f.write_text("# best = test_sharpe.idxmax()\n    # aligned = features.shift(-1)\n", encoding="utf8")
    assert scan_file(f) == []


def test_hit_fields_line_numbers_and_truncation(tmp_path):
    f = tmp_path / "h.py"
    long_tail = "x" * 300
    f.write_text(f"a = 1\nb = features.shift(-1)  # {long_tail}\n", encoding="utf8")
    (hit,) = scan_file(f)
    assert hit.path == f
    assert hit.line == 2
    assert hit.rule == "4 future shift"
    assert len(hit.text) == 140
    assert hit.text.startswith("b = features.shift(-1)")


def test_unreadable_or_missing_file_gives_no_hits(tmp_path):
    assert scan_file(tmp_path / "missing.py") == []


def test_directory_scan_filters_extensions_and_excluded_dirs(tmp_path):
    (tmp_path / "keep").mkdir()
    (tmp_path / "keep" / "a.py").write_text("x = s.shift(-1)\n", encoding="utf8")
    (tmp_path / "keep" / "notes.txt").write_text("x = s.shift(-1)\n", encoding="utf8")
    (tmp_path / ".venv" / "lib").mkdir(parents=True)
    (tmp_path / ".venv" / "lib" / "b.py").write_text("x = s.shift(-1)\n", encoding="utf8")
    found = sorted(p.name for p in iter_files([tmp_path]))
    assert found == ["a.py"]
    assert [h.path.name for h in scan_paths([tmp_path])] == ["a.py"]


def test_cli_exit_code_1_and_output_when_hits(tmp_path, capsys):
    f = tmp_path / "bad.py"
    f.write_text("y = s.shift(-2)\n", encoding="utf8")
    rc = main([str(f)])
    out = capsys.readouterr().out
    assert rc == 1
    assert f"{f}:1: [4 future shift] y = s.shift(-2)" in out
    assert "-- 1 hits" in out


def test_cli_exit_code_0_when_clean(tmp_path, capsys):
    f = tmp_path / "ok.py"
    f.write_text("y = s.shift(1)\n", encoding="utf8")
    assert main([str(f)]) == 0
    assert "-- 0 hits" in capsys.readouterr().out


def test_cli_as_subprocess_module_entry_point(tmp_path):
    f = tmp_path / "bad.py"
    f.write_text("best = test_sharpe.idxmax()\n", encoding="utf8")
    env = dict(os.environ, PYTHONPATH=str(PKG_ROOT))
    proc = subprocess.run(
        [sys.executable, "-m", "leakcheck", str(f)],
        capture_output=True, text=True, env=env, cwd=str(tmp_path), timeout=120,
    )
    assert proc.returncode == 1
    assert "[5 selection on test]" in proc.stdout

    ok = tmp_path / "ok.py"
    ok.write_text("x = 1\n", encoding="utf8")
    proc = subprocess.run(
        [sys.executable, "-m", "leakcheck", str(ok)],
        capture_output=True, text=True, env=env, cwd=str(tmp_path), timeout=120,
    )
    assert proc.returncode == 0


def _notebook(cells):
    import json
    nb = {"cells": cells, "metadata": {}, "nbformat": 4, "nbformat_minor": 5}
    return json.dumps(nb, indent=1)


def test_notebook_code_cells_are_scanned_with_cell_and_line(tmp_path, capsys):
    f = tmp_path / "study.ipynb"
    f.write_text(_notebook([
        {"cell_type": "markdown", "metadata": {}, "source": ["aligned = features.shift(-1)\n"]},
        {"cell_type": "code", "metadata": {}, "outputs": [], "execution_count": None,
         "source": ["import pandas as pd\n", "x = 1\n", "y = s.shift(-1)\n"]},
        {"cell_type": "code", "metadata": {}, "outputs": [], "execution_count": None,
         "source": "best = test_sharpe.idxmax()"},
    ]), encoding="utf8")
    hits = scan_file(f)
    assert [(h.cell, h.line, h.rule) for h in hits] == [
        (2, 3, "4 future shift"), (3, 1, "5 selection on test")]
    assert main([str(f)]) == 1
    out = capsys.readouterr().out
    assert f"{f}:cell 2:3: [4 future shift] y = s.shift(-1)" in out
    assert f"{f}:cell 3:1: [5 selection on test]" in out


def test_notebook_markdown_and_outputs_are_ignored(tmp_path):
    f = tmp_path / "clean.ipynb"
    f.write_text(_notebook([
        {"cell_type": "markdown", "metadata": {}, "source": "best = test_sharpe.idxmax()"},
        {"cell_type": "code", "metadata": {}, "execution_count": 1, "source": "x = s.shift(1)",
         "outputs": [{"output_type": "stream", "name": "stdout", "text": ["y = s.shift(-1)\n"]}]},
    ]), encoding="utf8")
    assert scan_file(f) == []
    assert main([str(f)]) == 0


def test_invalid_notebook_json_falls_back_to_text_scan(tmp_path):
    f = tmp_path / "broken.ipynb"
    f.write_text("not json\ny = s.shift(-1)\n", encoding="utf8")
    (hit,) = scan_file(f)
    assert hit.cell is None and hit.line == 2 and hit.rule == "4 future shift"


def test_cli_missing_path_exits_2_with_message(tmp_path, capsys):
    rc = main([str(tmp_path / "does_not_exist")])
    err = capsys.readouterr().err
    assert rc == 2
    assert "path does not exist" in err and "does_not_exist" in err


def test_cli_help_and_version(capsys):
    from leakcheck import __version__
    with pytest.raises(SystemExit) as e:
        main(["--help"])
    assert e.value.code == 0
    out = capsys.readouterr().out
    assert "usage: leakcheck" in out and "Exit code" in out
    with pytest.raises(SystemExit) as e:
        main(["--version"])
    assert e.value.code == 0
    assert capsys.readouterr().out.strip() == f"leakcheck {__version__}"
