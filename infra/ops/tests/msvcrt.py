"""Test-only stand-in for Windows' msvcrt.locking on Linux and macOS.

state_store.py takes a non-blocking, exclusive lock on one byte of a lock file (LK_NBLCK) and releases it
(LK_UNLCK). On Windows the built-in msvcrt is found first and this file is never imported. Elsewhere POSIX
record locks give the same exclusion between processes, which is what tests/test_state_store_concurrency.py
checks with real separate processes; CI also runs the suite on Windows against the real lock. Added for the
public repository (December 2026).
"""
import fcntl
import os

LK_UNLCK, LK_NBLCK = 0, 2


def locking(fd, mode, nbytes):
    cmd = fcntl.LOCK_UN if mode == LK_UNLCK else fcntl.LOCK_EX | fcntl.LOCK_NB
    fcntl.lockf(fd, cmd, nbytes, 0, os.SEEK_CUR)
