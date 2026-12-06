"""The command line: the data contract holds there too, and errors are short."""
from __future__ import annotations

import json

import numpy as np
import pandas as pd

from deal_lab import __version__
from deal_lab.cli import main

from conftest import frames_from_path, random_walk


def _csvs(tmp_path, naive=False):
    e, p = frames_from_path(random_walk(12 * 600, per=12), 3600, 300, wiggle=0.01)
    if naive:
        e["ts"] = e["ts"].dt.tz_localize(None)
        p["ts"] = p["ts"].dt.tz_localize(None)
    e.to_csv(tmp_path / "e.csv", index=False)
    p.to_csv(tmp_path / "p.csv", index=False)
    return ["--entry", str(tmp_path / "e.csv"), "--path", str(tmp_path / "p.csv"),
            "--symbol", "X"]


def test_calendar_reports_bar_length_and_alignment(tmp_path, capsys):
    assert main(["calendar", *_csvs(tmp_path)]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["entry_bar_seconds"] == 3600 and out["sub_per_entry"] == 12
    assert out["alignment"]["best_shift"] == 0


def test_naive_csv_needs_tz(tmp_path, capsys):
    args = _csvs(tmp_path, naive=True)
    assert main(["calendar", *args]) == 2
    assert "no timezone" in capsys.readouterr().err
    assert main(["calendar", *args, "--tz", "UTC"]) == 0


def test_audit(tmp_path, capsys):
    pd.DataFrame({"pnl": np.random.default_rng(0).normal(0, 1, 50)}).to_csv(
        tmp_path / "t.csv", index=False)
    assert main(["audit", "--trades", str(tmp_path / "t.csv")]) == 0
    assert json.loads(capsys.readouterr().out)["n"] == 50


def test_version(capsys):
    try:
        main(["--version"])
    except SystemExit as e:
        assert e.code == 0
    assert __version__ in capsys.readouterr().out
