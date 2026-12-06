"""Experiment registry — tracks all experiments in a single JSON file.

The registry is the central index that an AI agent reads before proposing
new experiments and updates after completing them.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

EXPERIMENTS_DIR = Path(__file__).resolve().parents[3] / "experiments"
REGISTRY_PATH = EXPERIMENTS_DIR / "registry.json"


def load_registry() -> list[dict]:
    if not REGISTRY_PATH.exists():
        return []
    return json.loads(REGISTRY_PATH.read_text())


def save_registry(entries: list[dict]) -> None:
    REGISTRY_PATH.parent.mkdir(parents=True, exist_ok=True)
    REGISTRY_PATH.write_text(json.dumps(entries, indent=2, default=str) + "\n")


def next_experiment_id(registry: list[dict]) -> str:
    if not registry:
        return "exp_001"
    ids = [e["id"] for e in registry]
    max_num = max(int(i.split("_")[1]) for i in ids)
    return f"exp_{max_num + 1:03d}"


def find_by_id(registry: list[dict], exp_id: str) -> dict | None:
    for entry in registry:
        if entry["id"] == exp_id:
            return entry
    return None


def is_duplicate_config(registry: list[dict], config_hash: str) -> str | None:
    """Check if a config was already tested. Returns experiment ID if found."""
    for entry in registry:
        if entry.get("config_hash") == config_hash:
            return entry["id"]
    return None


def find_closest_parent(registry: list[dict], config: dict) -> str | None:
    """Find the most similar completed experiment to use as parent.

    Simple heuristic: matches on model name + strategy name.
    Returns experiment ID or None.
    """
    candidates = [
        e for e in registry
        if e.get("status") == "done"
        and e.get("config", {}).get("model", {}).get("name") == config.get("model", {}).get("name")
        and e.get("config", {}).get("strategy", {}).get("name") == config.get("strategy", {}).get("name")
    ]
    if not candidates:
        return None
    # Return most recent
    return candidates[-1]["id"]


def create_entry(
    registry: list[dict],
    hypothesis: str,
    config: dict,
    config_hash: str,
    git_commit: str | None = None,
    parent: str | None = None,
) -> dict:
    """Create a new registry entry (status='running')."""
    entry = {
        "id": next_experiment_id(registry),
        "date": datetime.now().isoformat(timespec="seconds"),
        "hypothesis": hypothesis,
        "status": "running",
        "config": config,
        "config_hash": config_hash,
        "git_commit": git_commit,
        "data_hash": None,
        "parent": parent,
        "metrics": {},
        "conclusion": None,
    }
    return entry


def complete_entry(
    entry: dict,
    metrics: dict,
    conclusion: str,
    data_hash: str | None = None,
) -> dict:
    """Mark an experiment as completed with results."""
    entry["status"] = "done"
    entry["metrics"] = metrics
    entry["conclusion"] = conclusion
    if data_hash:
        entry["data_hash"] = data_hash
    return entry


def fail_entry(entry: dict, error: str) -> dict:
    entry["status"] = "failed"
    entry["conclusion"] = f"FAILED: {error}"
    return entry
