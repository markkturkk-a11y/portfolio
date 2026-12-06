"""Tests for RunnerManager.tick() retry logic."""

import uuid
from unittest.mock import MagicMock, patch

from algotrading_platform.control_plane import runner_manager as rm_mod
from algotrading_platform.control_plane.runner_manager import RunnerManager


def _proc(poll_value=None):
    p = MagicMock()
    p.poll.return_value = poll_value
    p.pid = 42
    return p


def test_tick_schedules_retry_on_crash(tmp_path, monkeypatch):
    monkeypatch.setattr(rm_mod, "RETRY_BACKOFFS_SEC", (30, 60, 120))
    crashed = _proc(poll_value=1)
    with patch("subprocess.Popen", return_value=crashed):
        mgr = RunnerManager(logs_dir=str(tmp_path))
        run_id = uuid.uuid4()
        mgr.spawn(run_id)
        failed = mgr.tick()
        assert failed == []  # not failed, waiting for retry
        slot = mgr._slots[run_id]
        assert slot.crashed is True
        assert slot.next_retry_at is not None


def test_tick_respawns_after_backoff(tmp_path, monkeypatch):
    monkeypatch.setattr(rm_mod, "RETRY_BACKOFFS_SEC", (0,))  # immediate retry
    crashed = _proc(poll_value=1)
    new = _proc(poll_value=None)
    popen_calls = [crashed, new]

    with patch("subprocess.Popen", side_effect=lambda *a, **k: popen_calls.pop(0)):
        mgr = RunnerManager(logs_dir=str(tmp_path))
        run_id = uuid.uuid4()
        mgr.spawn(run_id)
        # first tick: marks crashed + schedules retry in 0 sec → respawns in the same tick.
        failed = mgr.tick()
        assert failed == []
        # New process is alive:
        assert mgr._slots[run_id].proc is new
        assert mgr._slots[run_id].attempts == 1


def test_tick_marks_failed_after_max_attempts(tmp_path, monkeypatch):
    monkeypatch.setattr(rm_mod, "RETRY_BACKOFFS_SEC", (0, 0))  # 2 retries of 0s each
    procs = [_proc(poll_value=1), _proc(poll_value=1), _proc(poll_value=1)]
    with patch("subprocess.Popen", side_effect=lambda *a, **k: procs.pop(0) if procs else _proc(1)):
        mgr = RunnerManager(logs_dir=str(tmp_path))
        run_id = uuid.uuid4()
        mgr.spawn(run_id)
        # tick #1: 1st proc dead. attempts(0) < 2 → respawn → attempts=1.
        mgr.tick()
        assert mgr._slots[run_id].attempts == 1
        # tick #2: 2nd proc also dead. attempts(1) < 2 → respawn → attempts=2.
        mgr.tick()
        assert mgr._slots[run_id].attempts == 2
        # tick #3: 3rd proc also dead. attempts(2) >= 2 → failed.
        failed = mgr.tick()
        assert run_id in failed
        assert run_id not in mgr._slots


def test_reap_dead_still_works(tmp_path):
    """reap_dead() (the one-shot reaper without retries) still works."""
    with patch("subprocess.Popen", return_value=_proc(poll_value=1)):
        mgr = RunnerManager(logs_dir=str(tmp_path))
        run_id = uuid.uuid4()
        mgr.spawn(run_id)
        dead = mgr.reap_dead()
        assert run_id in dead
        assert run_id not in mgr._slots
