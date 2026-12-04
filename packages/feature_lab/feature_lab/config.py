from __future__ import annotations
from pathlib import Path
import yaml

DEFAULT_PATH = Path(__file__).resolve().parent / "configs" / "default.yaml"

def load_config(mode: str, path: str | None = None) -> dict:
    if mode not in ("fast", "full"):
        raise ValueError(f"mode must be 'fast' or 'full', got {mode!r}")
    raw = yaml.safe_load(Path(path or DEFAULT_PATH).read_text())
    merged = dict(raw.get("shared", {}))
    merged.update(raw.get(mode, {}))
    return merged
