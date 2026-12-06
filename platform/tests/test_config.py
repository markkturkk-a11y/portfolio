from __future__ import annotations

import textwrap
from pathlib import Path

import pytest

from algotrading_platform.config.loader import config_hash, load_config, merge_overrides


def _write(tmp: Path, content: str) -> Path:
    p = tmp / "c.yaml"
    p.write_text(textwrap.dedent(content))
    return p


def test_load_minimal(tmp_path):
    p = _write(tmp_path, """
        strategy: { name: foo.Bar }
        data: { symbol: EURUSD, start: 2024-01-01, end: 2024-02-01 }
    """)
    cfg = load_config(p)
    assert cfg.strategy.name == "foo.Bar"
    assert cfg.data.symbol == "EURUSD"
    assert cfg.ml.enabled is False
    assert cfg.ml.debug.sample_rate == 1.0


def test_extra_fields_rejected(tmp_path):
    p = _write(tmp_path, """
        strategy: { name: foo.Bar, unknown_field: 1 }
        data: { symbol: EURUSD }
    """)
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        load_config(p)


def test_config_hash_excludes_live(tmp_path):
    base = _write(tmp_path, """
        strategy: { name: foo.Bar }
        data: { symbol: EURUSD, start: 2024-01-01, end: 2024-02-01 }
        live: { duration_hours: 1 }
    """)
    cfg = load_config(base)
    cfg2 = cfg.model_copy(update={"live": cfg.live.model_copy(update={"duration_hours": 999})})
    assert config_hash(cfg) == config_hash(cfg2)


def test_merge_overrides_deep(tmp_path):
    p = _write(tmp_path, """
        strategy: { name: foo.Bar }
        data: { symbol: EURUSD, start: 2024-01-01, end: 2024-02-01 }
        params: { rsi_period: 14, oversold: 30 }
    """)
    cfg = load_config(p)
    new_cfg = merge_overrides(cfg, {"params": {"rsi_period": 21}})
    assert new_cfg.params == {"rsi_period": 21, "oversold": 30}


def test_strategy_s3_source_and_class_accepted(tmp_path):
    import yaml

    from algotrading_platform.config.loader import load_config

    p = tmp_path / 'live.yaml'
    p.write_text(yaml.safe_dump({
        'strategy': {
            'name': 'rsi.RSIReversal',
            's3_source': 's3://algotrading-platform/strategies/rsi/v1.2.py',
            'class': 'RSIReversal',
        },
        'ml': {'enabled': False},
        'params': {},
        'data': {'symbol': 'EUR/USD', 'timeframes': ['M5'], 'start': '2024-01-01', 'end': '2024-02-01'},
        'venue': {'leverage': 30, 'starting_balance': 10000},
    }))
    cfg = load_config(str(p))
    assert cfg.strategy.s3_source == 's3://algotrading-platform/strategies/rsi/v1.2.py'
    assert cfg.strategy.class_ == 'RSIReversal'

