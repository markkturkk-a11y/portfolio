"""YAML config loading + canonical hashing for dedup."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import yaml

from algotrading_platform.config.schema import RunConfig


def load_config(path: str | Path) -> RunConfig:
    raw = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    return RunConfig.model_validate(raw)


def load_config_from_string(yaml_text: str) -> RunConfig:
    raw = yaml.safe_load(yaml_text)
    return RunConfig.model_validate(raw)


def load_config_from_dict(data: dict) -> RunConfig:
    return RunConfig.model_validate(data)


def config_hash(cfg: RunConfig, *, exclude: tuple[str, ...] = ("live",)) -> str:
    """Stable SHA256 of the config. Live section excluded by default so the same
    research config produces the same hash regardless of live overrides.
    """
    data = cfg.model_dump(mode="json", exclude_none=False)
    for k in exclude:
        data.pop(k, None)
    canonical = json.dumps(data, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def merge_overrides(cfg: RunConfig, overrides: dict[str, Any]) -> RunConfig:
    """Deep-merge a partial dict of overrides into the config and re-validate."""
    base = cfg.model_dump(mode="python")
    _deep_merge(base, overrides)
    return RunConfig.model_validate(base)


def _deep_merge(base: dict, override: dict) -> None:
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            _deep_merge(base[k], v)
        else:
            base[k] = v
