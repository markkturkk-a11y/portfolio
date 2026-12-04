"""Regression checks for bench/run_dr_struct.py (review findings on H3: D4 leak, small cells, test window, BH)."""
import numpy as np
import pandas as pd

from bench import run_dr_struct as rd
from bench.lib import stats


def _frame(rows):
    """rows: list of (true, disp_a, disp_b, kind) -> events-like frame."""
    return pd.DataFrame(rows, columns=["true", "disp_a", "disp_b", "kind"]).assign(year=2000)


def test_fisher_boundary_and_small_cell_flag():
    # DEVGOLD flips, definition (b): 2/2 true with displacement vs 4/23 without.
    sub = _frame([(1, 0, 1, "flip")] * 2 + [(0, 0, 0, "flip")] * 19 + [(1, 0, 0, "flip")] * 4)
    s = rd.split_masks(sub, sub["disp_b"] == 1, sub["disp_b"] == 0)
    assert (s["n_with"], s["k_with"], s["n_without"], s["k_without"]) == (2, 2, 23, 4)
    assert s["small_cell"] and s["min_cell"] == 0      # 2/2 leaves an empty false cell
    # normal approximation (spec test) and exact Fisher (sensitivity) both use one-sided with > without
    assert s["p_one_sided"] < 0.05
    assert abs(s["p_fisher_one_sided"] - 0.05) < 1e-9


def test_split_stats_matches_two_prop_test():
    rng = np.random.default_rng(3)
    sub = _frame([(int(rng.random() < 0.3), int(rng.random() < 0.5), 0, "flip") for _ in range(200)])
    s = rd.split_stats(sub, "disp_a")
    t = stats.two_prop_test(s["k_with"], s["n_with"], s["k_without"], s["n_without"])
    assert s["p_one_sided"] == t["p_one_sided"]
    assert not s["small_cell"]


def test_a_only_masks_isolate_bar_i_plus_1_displacement():
    sub = _frame([(1, 1, 1, "flip"), (1, 1, 0, "flip"), (0, 1, 0, "flip"), (0, 0, 0, "flip"), (1, 0, 0, "flip")])
    m_w, m_wo = rd.a_only_masks(sub)
    s = rd.split_masks(sub, m_w, m_wo)
    assert (s["n_with"], s["k_with"]) == (2, 1)        # rows with disp_a=1 and disp_b=0
    assert (s["n_without"], s["k_without"]) == (2, 1)  # rows with disp_a=0


def test_bh_family_flags_and_keeps_market_shifts_out():
    h3 = pd.DataFrame([
        {"table": "H3", "asset": "X", "kind": "flip", "definition": "a", "p_one_sided": 0.001},
        {"table": "H3", "asset": "Y", "kind": "flip", "definition": "a", "p_one_sided": 0.20},
        {"table": "H3", "asset": "X", "kind": "flip", "definition": "b", "p_one_sided": 0.04},
        {"table": "H3", "asset": "X", "kind": "market_shift", "definition": "a", "p_one_sided": 0.0001},
    ])
    out = rd.bh_family(h3)
    flags = out["bh_family_reject"].tolist()
    assert flags[0] is True and flags[1] is False
    assert flags[3] == ""                               # market shifts are not in the family
    assert flags[2] is False                            # among 3 flip tests the rank-2 threshold is 0.05*2/3 = 0.033 < 0.04


def test_devsyn_engine_flag_is_superset_of_causal_flag():
    """Empirical premise of D4 for the dev fixture: the causal flag (b) never fires where (a) is 0."""
    df = rd.rc.load(next(a for a in rd.rc.DEV if a.name == "DEVSYN"))
    ev, _ = rd.build_events(df, "DEVSYN")
    assert len(ev) > 0
    assert not ((ev["disp_b"] == 1) & (ev["disp_a"] == 0)).any()
