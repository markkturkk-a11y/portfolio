import uuid
from unittest.mock import MagicMock, patch

import pytest

from algotrading_platform.control_plane.runner_manager import MAX_CONCURRENT, RunnerManager


def _fake_proc(poll_value=None):
    proc = MagicMock()
    proc.poll.return_value = poll_value
    proc.pid = 42
    return proc


def test_spawn_starts_subprocess(tmp_path):
    with patch("subprocess.Popen") as Popen:
        Popen.return_value = _fake_proc()
        mgr = RunnerManager(logs_dir=str(tmp_path))
        run_id = uuid.uuid4()
        mgr.spawn(run_id)
        Popen.assert_called_once()
        args, kwargs = Popen.call_args
        cmd = args[0]
        assert "algotrading_platform.runners.live" in cmd
        assert str(run_id) in cmd


def test_spawn_over_limit_raises(tmp_path):
    with patch("subprocess.Popen") as Popen:
        Popen.side_effect = lambda *a, **k: _fake_proc()
        mgr = RunnerManager(logs_dir=str(tmp_path))
        for _ in range(MAX_CONCURRENT):
            mgr.spawn(uuid.uuid4())
        with pytest.raises(RuntimeError, match="concurrent"):
            mgr.spawn(uuid.uuid4())


def test_stop_sends_sigterm(tmp_path):
    proc = _fake_proc()
    proc.wait.return_value = 0
    with patch("subprocess.Popen", return_value=proc):
        mgr = RunnerManager(logs_dir=str(tmp_path))
        run_id = uuid.uuid4()
        mgr.spawn(run_id)
        graceful = mgr.stop(run_id, timeout=1)
        proc.terminate.assert_called_once()
        assert graceful is True


def test_reap_dead_returns_crashed_ids(tmp_path):
    proc = _fake_proc(poll_value=1)
    with patch("subprocess.Popen", return_value=proc):
        mgr = RunnerManager(logs_dir=str(tmp_path))
        run_id = uuid.uuid4()
        mgr.spawn(run_id)
        dead = mgr.reap_dead()
        assert run_id in dead
        assert run_id not in mgr.alive_ids()
