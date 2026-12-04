"""Standalone worker script (NOT collected by pytest -- no test_ prefix)
used by tests/test_state_store_concurrency.py.

It is launched as a genuine, separate OS process (via subprocess.Popen) so
that concurrency tests exercise real cross-process contention on
state_store's lock file. Threads would not prove this: the GIL plus
msvcrt.locking's process-level semantics mean a thread-only test could pass
even with a broken or missing lock.

Usage:
    python _mp_worker.py pnl   <state_dir> <account_login> <amount> <iterations>
    python _mp_worker.py trade <state_dir> <account_login> <ticket> <iterations>
"""
import sys
from pathlib import Path

# Make the project root (parent of tests/) importable so `import state_store`
# works regardless of how/where this script is invoked from.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import state_store  # noqa: E402


def main() -> None:
    mode, state_dir, login_str, arg, iterations_str = sys.argv[1:6]
    state_store.STATE_DIR = Path(state_dir)
    login = int(login_str)
    iterations = int(iterations_str)

    if mode == "pnl":
        amount = float(arg)
        for _ in range(iterations):
            state_store.add_realized_pnl(login, amount)
    elif mode == "trade":
        ticket = int(arg)
        for i in range(iterations):
            state_store.set_open_trade(login, ticket, message_id=i, chat_id=0)
            state_store.pop_open_trade(login, ticket)
    else:
        raise ValueError(f"unknown mode: {mode}")


if __name__ == "__main__":
    main()
