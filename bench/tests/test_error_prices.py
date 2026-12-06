"""error_prices re-reads the committed run1 outputs; the numbers must match bugs.csv / scanner.csv / p5 exactly."""
import json

import pandas as pd
import pytest

from bench.post import error_prices as ep

RUN = ep.RUN

# The leakcheck hit list run_bugs/scanner.csv held local paths and is not in the public copy.
pytestmark = pytest.mark.skipif(not (RUN / "run_bugs" / "scanner.csv").exists(),
                                reason="run_bugs/scanner.csv is not published")


def _inputs():
    bugs = pd.read_csv(RUN / "run_bugs" / "bugs.csv")
    scanner = ep._scanner(RUN / "run_bugs" / "scanner.csv")
    p5 = pd.read_csv(RUN / "posthoc" / "p5_i7_naive_vs_deflated.csv")
    run = json.loads((RUN / "run_bugs" / "summary.json").read_text())
    bh = ep._bh_sharpe(pd.read_csv(RUN / "run_ml" / "strategies.csv"), float(run["cost_bp"]))
    return bugs, scanner, p5, bh, run


def test_table_matches_run1_outputs():
    bugs, scanner, p5, bh, _ = _inputs()
    t = ep.price_table(bugs, scanner, p5, bh)
    r = t[(t.bug == "I2") & (t.asset == "SPY") & (t.metric == "rank IC h=5")].iloc[0]
    src = bugs[(bugs.bug == "I2") & (bugs.asset == "SPY")]
    assert r["clean"] == src[src.version == "clean"]["ic_mean"].iloc[0]
    assert r["buggy"] == src[src.version == "buggy"]["ic_mean"].iloc[0]
    assert r["diff"] == r["buggy"] - r["clean"] and r["buggy_significant"] is True
    assert {b: scanner[b]["hits"] > 0 for b in scanner} == {
        "I1": False, "I2": True, "I3": False, "I4": True, "I5": False, "I6": True, "I7": True, "I8": False}
    psr = t[(t.bug == "I7") & (t.asset == "QQQ") & t.metric.str.startswith("naive PSR")]["buggy"].iloc[0]
    assert psr == p5[p5.asset == "QQQ"]["naive_psr_raw_vs_0"].iloc[0]
    assert len(t) == 3 * (5 * 2 + 2 + 2 + 1) + 2                 # GSPC62 has no P5 row
    assert abs(bh["SPY"] - 0.329) < 5e-4 and abs(bh["QQQ"] - 0.648) < 5e-4


def test_markdown_prints_psr_with_four_digits():
    bugs, scanner, p5, bh, run = _inputs()
    md = ep.markdown(ep.price_table(bugs, scanner, p5, bh), {b: b for b in scanner}, bh, run)
    assert "0.9997" in md and "recall on the injected code: 4 of 8 (I2, I4, I6, I7)" in md
