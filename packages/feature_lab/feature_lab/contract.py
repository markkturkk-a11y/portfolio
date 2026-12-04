from __future__ import annotations
import importlib.util
from dataclasses import dataclass
from typing import Callable, Optional
import pandas as pd

VALID_KINDS = {"continuous", "binary", "categorical"}

@dataclass
class Feature:
    name: str
    kind: str
    warmup: int
    seed: Optional[int]
    compute: Callable[[pd.DataFrame], pd.Series]

def validate_meta(meta: dict) -> None:
    for key in ("name", "kind", "warmup", "seed"):
        if key not in meta:
            raise ValueError(f"META missing required key: {key}")
    if not isinstance(meta["name"], str):
        raise ValueError("META name must be a str")
    if meta["kind"] not in VALID_KINDS:
        raise ValueError(f"META kind must be one of {VALID_KINDS}, got {meta['kind']!r}")
    if not isinstance(meta["warmup"], int) or meta["warmup"] < 0:
        raise ValueError("META warmup must be a non-negative int")
    if meta.get("seed") is not None and not isinstance(meta["seed"], int):
        raise ValueError("META seed must be an int or None")

def load_feature(path: str) -> Feature:
    spec = importlib.util.spec_from_file_location("_flab_feature", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    if not hasattr(module, "META") or not hasattr(module, "compute"):
        raise ValueError(f"{path} must define META and compute")
    validate_meta(module.META)
    m = module.META
    return Feature(m["name"], m["kind"], m["warmup"], m.get("seed"), module.compute)

def validate_output(df: pd.DataFrame, out: pd.Series) -> None:
    if not isinstance(out, pd.Series):
        raise ValueError("compute must return a pandas Series")
    if len(out) != len(df):
        raise ValueError(f"compute returned length {len(out)}, expected {len(df)}")
    if not out.index.equals(df.index):
        raise ValueError("compute output index must match input index")
