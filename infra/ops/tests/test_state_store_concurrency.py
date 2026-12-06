"""Proves the cross-process lock in state_store.py actually closes the
lost-update race described in the final-review finding: sibling bot
processes trading different symbols on the SAME MT5 account share one
state/telegram_<login>.json file, and each of set_open_trade/pop_open_trade/
add_realized_pnl is a load -> mutate -> save cycle that must be atomic with
respect to other processes.

These tests spawn genuine separate OS processes via subprocess.Popen
(see tests/_mp_worker.py), not threads. A thread-only test would not prove
cross-process safety: CPython's GIL already serializes most thread
interleavings around file I/O, and msvcrt.locking's mutual exclusion is a
process/handle-level OS primitive -- a thread-based test could pass even if
the lock were silently broken or removed, giving false confidence. Real
subprocesses exercise exactly the failure mode the finding describes.
"""
import json
import subprocess
import sys
from pathlib import Path

import state_store

WORKER = Path(__file__).parent / "_mp_worker.py"
PYTHON = sys.executable


def _run_workers(args_list, timeout=60):
    """Start all worker processes first (so they genuinely run concurrently),
    then wait for each to finish, asserting a clean exit."""
    procs = [
        subprocess.Popen(
            [PYTHON, str(WORKER), *args],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        for args in args_list
    ]
    for p in procs:
        out, _ = p.communicate(timeout=timeout)
        assert p.returncode == 0, f"worker exited with {p.returncode}, output:\n{out}"


def test_add_realized_pnl_no_lost_updates_across_real_processes(tmp_path, monkeypatch):
    """Six real OS processes each add a known delta to running_pnl many
    times, mirroring e.g. predict_xgb_bot.py XAUUSD / EURUSD / ... all
    running against the same account login. Without the lock this is a
    classic lost-update race: two processes read the same running_pnl,
    each computes its own new value, and whichever saves last wins --
    silently dropping the other's update. With the lock, every update must
    survive, so the final total must equal the exact expected sum.
    """
    login = 555000
    n_procs = 6
    iterations = 40
    amount = 1.0

    args_list = [
        ["pnl", str(tmp_path), str(login), str(amount), str(iterations)]
        for _ in range(n_procs)
    ]
    _run_workers(args_list)

    monkeypatch.setattr(state_store, "STATE_DIR", tmp_path)
    final = state_store.load_state(login)

    expected = n_procs * iterations * amount
    assert final["running_pnl"] == expected, (
        f"lost updates detected: expected {expected}, got {final['running_pnl']} "
        f"(missing {expected - final['running_pnl']})"
    )


def test_concurrent_set_pop_open_trade_no_deadlock_no_corruption(tmp_path, monkeypatch):
    """Two real OS processes hammer set_open_trade/pop_open_trade for the
    SAME ticket on the SAME account concurrently. This proves two things at
    once:
      1. No deadlock -- both processes must exit cleanly within the
         timeout (a broken lock/unlock pairing, e.g. missing try/finally,
         could wedge a process forever waiting on a lock nobody releases).
      2. No corruption -- the state file must remain valid JSON throughout
         (an un-serialized read-modify-write could produce a torn/invalid
         write, though save_state's atomic replace already guards the
         per-write half of that; this test guards the missing other half:
         the read-modify-write as a whole).
    """
    login = 555001
    ticket = 999
    iterations = 60

    args_list = [
        ["trade", str(tmp_path), str(login), str(ticket), str(iterations)],
        ["trade", str(tmp_path), str(login), str(ticket), str(iterations)],
    ]
    _run_workers(args_list, timeout=30)

    monkeypatch.setattr(state_store, "STATE_DIR", tmp_path)
    path = tmp_path / f"telegram_{login}.json"

    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)  # raises if the file was ever left corrupted

    # Both workers end each iteration with a pop, so the trade should not
    # be left open, and running_pnl (untouched here) stays at its default.
    assert data["open_trades"] == {}
    assert data["running_pnl"] == 0.0
