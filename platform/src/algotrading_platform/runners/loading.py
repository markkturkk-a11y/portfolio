"""Load strategy / predictor classes by dotted path.

Two sources are supported:
  1. Local importable module on PYTHONPATH (e.g. ``mypkg.strategies.RSIReversal``)
  2. A path-on-disk to a .py file (used after S3 pull on the live server)
"""

from __future__ import annotations

import importlib
import importlib.util
import sys
from pathlib import Path
from typing import Any


def import_dotted(dotted: str) -> Any:
    if ":" in dotted:
        module_path, _, attr = dotted.partition(":")
    elif "." in dotted:
        module_path, _, attr = dotted.rpartition(".")
    else:
        raise ValueError(f"can't parse dotted path: {dotted}")
    mod = importlib.import_module(module_path)
    return getattr(mod, attr)


def import_file(path: Path, *, attr: str) -> Any:
    spec = importlib.util.spec_from_file_location(path.stem, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load module from {path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[path.stem] = mod
    spec.loader.exec_module(mod)
    return getattr(mod, attr)


def resolve_class(dotted_or_path: str, *, attr: str | None = None) -> Any:
    """Resolve either ``module.path:Cls``, ``module.path.Cls`` or a filesystem path.

    For filesystem paths, ``attr`` must be provided.
    """
    p = Path(dotted_or_path)
    if p.exists() and p.suffix == ".py":
        if attr is None:
            raise ValueError("attr is required when loading from a file path")
        return import_file(p, attr=attr)
    return import_dotted(dotted_or_path)
