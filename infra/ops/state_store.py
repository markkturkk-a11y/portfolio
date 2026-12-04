"""Per-MT5-account persistence for the trade notifier: open-trade -> Telegram
message_id links, and the running realized-PnL counter. One JSON file per
account login, written atomically so a killed process never corrupts state.

Sibling bot processes trade different symbols on the same MT5 account (one
process per symbol, e.g. `predict_xgb_bot.py XAUUSD` and
`predict_xgb_bot.py EURUSD`), so several OS processes can share the same
state file for one login. The read-modify-write helpers below
(set_open_trade/pop_open_trade/add_realized_pnl) therefore take a
cross-process lock (via a dedicated per-account `.lock` file, using the
stdlib `msvcrt` module) around their load -> mutate -> save cycle so
concurrent updates from sibling processes never clobber each other.
"""
from __future__ import annotations

import json
import msvcrt
import os
import time
from contextlib import contextmanager
from pathlib import Path

STATE_DIR = Path(__file__).parent / "state"


def _state_path(account_login: int) -> Path:
    return STATE_DIR / f"telegram_{account_login}.json"


def _lock_path(account_login: int) -> Path:
    return STATE_DIR / f"telegram_{account_login}.lock"


@contextmanager
def _account_lock(account_login: int):
    """Cross-process mutex around the load->mutate->save read-modify-write
    cycle for one account's state file. Uses a dedicated lock file (kept
    separate from the .json state file so we don't interfere with
    save_state's atomic temp-file/os.replace dance) and locks a single byte
    of it via msvcrt.locking(). Acquisition blocks (polling) until the lock
    is free; release always happens via try/finally so a crash mid-operation
    can't leave the account permanently locked out for sibling processes.
    """
    STATE_DIR.mkdir(exist_ok=True)
    lock_path = _lock_path(account_login)
    if not lock_path.exists():
        lock_path.touch(exist_ok=True)

    lock_file = open(lock_path, "r+b")
    try:
        while True:
            try:
                lock_file.seek(0)
                msvcrt.locking(lock_file.fileno(), msvcrt.LK_NBLCK, 1)
                break
            except OSError:
                time.sleep(0.05)
        try:
            yield
        finally:
            lock_file.seek(0)
            msvcrt.locking(lock_file.fileno(), msvcrt.LK_UNLCK, 1)
    finally:
        lock_file.close()


def _default_state() -> dict:
    return {"running_pnl": 0.0, "open_trades": {}}


def load_state(account_login: int) -> dict:
    path = _state_path(account_login)
    if not path.exists():
        return _default_state()
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    data.setdefault("running_pnl", 0.0)
    data.setdefault("open_trades", {})
    return data


def save_state(account_login: int, state: dict) -> None:
    STATE_DIR.mkdir(exist_ok=True)
    path = _state_path(account_login)
    tmp_path = path.with_suffix(".json.tmp")
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2)
    os.replace(tmp_path, path)


def set_open_trade(account_login: int, ticket: int, message_id: int, chat_id: int) -> None:
    with _account_lock(account_login):
        state = load_state(account_login)
        state["open_trades"][str(ticket)] = {"message_id": message_id, "chat_id": chat_id}
        save_state(account_login, state)


def pop_open_trade(account_login: int, ticket: int) -> dict | None:
    with _account_lock(account_login):
        state = load_state(account_login)
        entry = state["open_trades"].pop(str(ticket), None)
        if entry is not None:
            save_state(account_login, state)
        return entry


def add_realized_pnl(account_login: int, amount: float) -> float:
    with _account_lock(account_login):
        state = load_state(account_login)
        state["running_pnl"] = state["running_pnl"] + amount
        save_state(account_login, state)
        return state["running_pnl"]
