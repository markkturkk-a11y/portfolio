"""Resolves per-bot MT5 connection parameters from a gitignored per-strategy
config file (mt5_account_<strategy>.json), falling back to the default
single-terminal mt5.initialize() when a bot hasn't been configured yet.
"""
from __future__ import annotations

import json
from pathlib import Path

import MetaTrader5 as mt5

CONFIG_DIR = Path(__file__).parent


def _config_path(strategy_name: str) -> Path:
    return CONFIG_DIR / f"mt5_account_{strategy_name}.json"


def initialize_from_env(strategy_name: str) -> bool:
    path = _config_path(strategy_name)
    if not path.exists():
        return mt5.initialize()

    with open(path, "r", encoding="utf-8") as f:
        config = json.load(f)

    terminal_path = config.get("terminal_path")
    login = config.get("login")
    password = config.get("password")
    server = config.get("server")

    login_fields = {"login": login, "password": password, "server": server}
    present = {k: v for k, v in login_fields.items() if v}
    if present and len(present) != 3:
        missing = sorted(set(login_fields) - set(present))
        print(
            f"mt5_connection: mt5_account_{strategy_name}.json has login/password/server "
            f"only partially set (missing: {', '.join(missing)}) -- all three must be "
            f"present together or all absent. Refusing to connect."
        )
        return False

    kwargs = {}
    if terminal_path:
        kwargs["path"] = terminal_path
    if len(present) == 3:
        kwargs["login"] = login
        kwargs["password"] = password
        kwargs["server"] = server

    return mt5.initialize(**kwargs)
