"""Account label and Telegram credential configuration for trade_notifier.

Account display names live in account_names.json (gitignored, since it maps
live MT5 logins to human-readable labels). Telegram credentials come from
environment variables so no token is ever committed.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

ACCOUNT_NAMES_PATH = Path(__file__).parent / "account_names.json"


class TelegramConfigError(RuntimeError):
    pass


def get_account_label(account_login: int) -> str:
    if not ACCOUNT_NAMES_PATH.exists():
        return str(account_login)
    with open(ACCOUNT_NAMES_PATH, "r", encoding="utf-8") as f:
        names = json.load(f)
    return names.get(str(account_login), str(account_login))


def get_telegram_credentials() -> tuple[str, str]:
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    chat_id = os.environ.get("TELEGRAM_CHAT_ID")
    if not token or not chat_id:
        raise TelegramConfigError(
            "TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID environment variables must both be set"
        )
    return token, chat_id
