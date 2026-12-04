"""Magic-number-to-strategy mapping, shared by trade_stats.py so the
strategy<->magic relationship (already duplicated as each bot's own MAGIC
constant) exists in exactly one place for reporting purposes.
"""
from __future__ import annotations

_BASES = {"Rules": 234002, "Chronos": 234003, "XGB": 234004}
_OFFSETS = {"XAUUSD": 0, "EURUSD": 10, "XAGUSD": 20}

STRATEGY_MAGICS: dict[str, set[int]] = {
    strategy: {base + offset for offset in _OFFSETS.values()}
    for strategy, base in _BASES.items()
}

# CatBoost is EURUSD-only (model trained specifically for that symbol), so
# it uses a single fixed magic rather than the multi-symbol offset pattern.
STRATEGY_MAGICS["CatBoost"] = {234006}
