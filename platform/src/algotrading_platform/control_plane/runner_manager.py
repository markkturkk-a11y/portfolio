"""Supervisor for runner processes.

Starts `python -m algotrading_platform.runners.live --run-id <uuid>` as a subprocess.
Health check: crashed processes are retried with backoff 30/60/120s; after 3 failures
they are marked `failed` (the control plane marks the DB + releases the MT5 account).
"""

from __future__ import annotations

import logging
import os
import subprocess
import sys
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from threading import Lock

log = logging.getLogger(__name__)

MAX_CONCURRENT = 5
RETRY_BACKOFFS_SEC = (30, 60, 120)


@dataclass
class _RunSlot:
    proc: subprocess.Popen
    log_file: object
    attempts: int = 0
    next_retry_at: float | None = None  # monotonic timestamp
    crashed: bool = False               # process died but retry limit not reached
    failed: bool = False                # retry limit reached, control plane must release


class RunnerManager:
    def __init__(self, logs_dir: str = "/runs_logs"):
        self._slots: dict[uuid.UUID, _RunSlot] = {}
        self._lock = Lock()
        self._logs_dir = Path(logs_dir)
        self._logs_dir.mkdir(parents=True, exist_ok=True)

    # ---- spawn / stop ----
    def spawn(self, run_id: uuid.UUID) -> None:
        with self._lock:
            if self._count_active_locked() >= MAX_CONCURRENT:
                raise RuntimeError(f"max {MAX_CONCURRENT} concurrent runs reached")
            slot = self._spawn_locked(run_id)
            self._slots[run_id] = slot

    def _spawn_locked(self, run_id: uuid.UUID, attempts: int = 0) -> _RunSlot:
        log_path = self._logs_dir / f"{run_id}.log"
        log_file = open(log_path, "ab")
        cmd = [
            sys.executable,
            "-u",
            "-m",
            "algotrading_platform.runners.live",
            "--run-id",
            str(run_id),
        ]
        proc = subprocess.Popen(
            cmd,
            stdout=log_file,
            stderr=subprocess.STDOUT,
            env=os.environ.copy(),
        )
        log.info("runner spawned run_id=%s pid=%s attempt=%d log=%s",
                 run_id, proc.pid, attempts + 1, log_path)
        return _RunSlot(proc=proc, log_file=log_file, attempts=attempts)

    def stop(self, run_id: uuid.UUID, timeout: int = 30) -> bool:
        slot = self._slots.get(run_id)
        if slot is None:
            return False
        proc = slot.proc
        if proc.poll() is not None:
            self._cleanup(run_id)
            return True
        proc.terminate()
        try:
            proc.wait(timeout=timeout)
            graceful = True
        except subprocess.TimeoutExpired:
            log.warning("runner %s did not exit in %ds, killing", run_id, timeout)
            proc.kill()
            proc.wait(timeout=5)
            graceful = False
        self._cleanup(run_id)
        return graceful

    def stop_all(self, timeout: int = 30) -> list[uuid.UUID]:
        stopped = []
        for run_id in list(self._slots.keys()):
            self.stop(run_id, timeout=timeout)
            stopped.append(run_id)
        return stopped

    # ---- health check ----
    def tick(self) -> list[uuid.UUID]:
        """One health-check pass. Returns run_ids marked as 'failed'
        (hit the retry limit) — the control plane will handle them (release account,
        UPDATE runs.status=failed).

        Inside: crashed processes → schedule retry with backoff; when the
        retry time comes → respawn; when the limit is exceeded → slot.failed=True.
        """
        now = time.monotonic()
        failed_ids: list[uuid.UUID] = []
        with self._lock:
            for run_id, slot in list(self._slots.items()):
                rc = slot.proc.poll()
                if rc is None:
                    continue  # alive
                # Process is dead. Decision: retry or let it die.
                if not slot.crashed:
                    slot.crashed = True
                    if slot.attempts < len(RETRY_BACKOFFS_SEC):
                        backoff = RETRY_BACKOFFS_SEC[slot.attempts]
                        slot.next_retry_at = now + backoff
                        log.warning("runner %s crashed rc=%s, retry in %ds (attempt %d/%d)",
                                    run_id, rc, backoff, slot.attempts + 1, len(RETRY_BACKOFFS_SEC))
                    else:
                        slot.failed = True
                        failed_ids.append(run_id)
                        log.error("runner %s permanently failed (attempts=%d)", run_id, slot.attempts)
                        # cleanup below after removing the slot
                        continue
                # Time to respawn?
                if slot.crashed and slot.next_retry_at is not None and now >= slot.next_retry_at:
                    # Close the old log file, open a new writer.
                    try:
                        if not slot.log_file.closed:
                            slot.log_file.close()
                    except Exception:
                        pass
                    new_slot = self._spawn_locked(run_id, attempts=slot.attempts + 1)
                    self._slots[run_id] = new_slot

            # Remove failed slots
            for run_id in failed_ids:
                slot = self._slots.pop(run_id, None)
                if slot is not None and not slot.log_file.closed:
                    try:
                        slot.log_file.close()
                    except Exception:
                        pass
        return failed_ids

    def reap_dead(self) -> list[uuid.UUID]:
        """Backwards-compat: one-shot reap of all dead processes (no retry logic).

        Used in simple unit tests. In prod tick() is used.
        """
        dead = []
        with self._lock:
            for run_id, slot in list(self._slots.items()):
                if slot.proc.poll() is not None:
                    dead.append(run_id)
                    self._cleanup_locked(run_id)
        return dead

    def alive_ids(self) -> list[uuid.UUID]:
        return [rid for rid, s in self._slots.items() if s.proc.poll() is None]

    def exit_code(self, run_id: uuid.UUID) -> int | None:
        slot = self._slots.get(run_id)
        if slot is None:
            return None
        return slot.proc.poll()

    def _count_active_locked(self) -> int:
        return len(self._slots)

    def _cleanup(self, run_id: uuid.UUID) -> None:
        with self._lock:
            self._cleanup_locked(run_id)

    def _cleanup_locked(self, run_id: uuid.UUID) -> None:
        slot = self._slots.pop(run_id, None)
        if slot is not None and not slot.log_file.closed:
            try:
                slot.log_file.close()
            except Exception:
                pass
