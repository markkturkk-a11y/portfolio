"""Experiment runner — loads config, runs backtest, saves results.

This is the main entry point for the AI agent to execute experiments.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import traceback
from pathlib import Path

import yaml

from ..data.features import add_atr
from ..data.loader import load_asset_data
from ..backtest.engine import run_backtest
from ..backtest.metrics import compute_metrics
from ..models.chronos import ChronosPredictor
from . import registry
from .reports import write_reports

# Model and strategy registries for config-driven instantiation
MODEL_REGISTRY: dict[str, type] = {
    "chronos": ChronosPredictor,
}

# Public copy: the original registry held one strategy, "multi_tf" (MultiTFStrategy), whose
# rules and parameters are not published. Register your own BaseStrategy subclass here.
STRATEGY_REGISTRY: dict[str, type] = {}


def hash_config(config: dict) -> str:
    raw = json.dumps(config, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode()).hexdigest()[:12]


def hash_data_files(base_path: str | Path, timeframes: dict[str, str]) -> str:
    """Compute combined hash of data files."""
    h = hashlib.sha256()
    base = Path(base_path)
    for _, filename in sorted(timeframes.items()):
        path = base / filename
        if path.exists():
            h.update(path.read_bytes())
    return h.hexdigest()[:12]


def get_git_commit() -> str | None:
    try:
        result = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            capture_output=True, text=True, timeout=5,
        )
        return result.stdout.strip() or None
    except Exception:
        return None


def _build_predictor(config: dict):
    model_cfg = config["model"]
    cls = MODEL_REGISTRY[model_cfg["name"]]
    return cls(**model_cfg.get("params", {}))


def _build_strategy(config: dict, predictor):
    strat_cfg = config["strategy"]
    cls = STRATEGY_REGISTRY[strat_cfg["name"]]
    return cls(predictor=predictor, **strat_cfg.get("params", {}))


def run_experiment(
    config_path: str | Path,
    hypothesis: str,
    experiments_dir: str | Path | None = None,
) -> dict:
    """Run a complete experiment from a config file.

    Args:
        config_path: path to YAML config.
        hypothesis: description of what we're testing.
        experiments_dir: override for experiments output directory.

    Returns:
        The registry entry dict with results.
    """
    config_path = Path(config_path)
    print(f"[1/7] Loading config from {config_path}...")
    config = yaml.safe_load(config_path.read_text())

    exp_dir = Path(experiments_dir) if experiments_dir else registry.EXPERIMENTS_DIR
    reg = registry.load_registry()

    # Check for duplicate
    cfg_hash = hash_config(config)
    dup = registry.is_duplicate_config(reg, cfg_hash)
    if dup:
        print(f"Config already tested in {dup}. Skipping.")
        return registry.find_by_id(reg, dup)

    # Create entry
    print(f"[2/7] Creating experiment entry (hash={cfg_hash})...")
    git_commit = get_git_commit()
    parent = registry.find_closest_parent(reg, config)
    entry = registry.create_entry(reg, hypothesis, config, cfg_hash, git_commit, parent)
    reg.append(entry)
    registry.save_registry(reg)

    exp_id = entry["id"]
    exp_path = exp_dir / exp_id
    exp_path.mkdir(parents=True, exist_ok=True)
    print(f"       {exp_id} | parent={parent or 'none (baseline)'} | git={git_commit}")

    # Save config and hypothesis
    (exp_path / "config.yaml").write_text(yaml.dump(config, default_flow_style=False))
    (exp_path / "hypothesis.md").write_text(
        f"# Hypothesis: {hypothesis}\n\n"
        f"## Config hash\n{cfg_hash}\n\n"
        f"## Parent\n{parent or 'none (baseline)'}\n\n"
        f"## Git commit\n{git_commit}\n"
    )

    try:
        # Load data
        print(f"[3/7] Loading data...")
        asset = config["data"]["assets"][0]
        data = load_asset_data(config["data"]["base_path"], asset["timeframes"])
        h1 = add_atr(data["h1"])
        d1 = data["d1"]
        w1 = data["w1"]
        print(f"       H1: {len(h1):,} bars | D1: {len(d1):,} bars | W1: {len(w1):,} bars")

        data_hash = hash_data_files(config["data"]["base_path"], asset["timeframes"])
        (exp_path / "data_manifest.json").write_text(json.dumps({
            "files": {
                tf: {"filename": fname, "rows": len(data[tf])}
                for tf, fname in asset["timeframes"].items()
            },
            "combined_hash": data_hash,
        }, indent=2) + "\n")

        # Build components
        model_name = config["model"]["name"]
        strategy_name = config["strategy"]["name"]
        print(f"[4/7] Building model '{model_name}'...")
        predictor = _build_predictor(config)
        print(f"       Model loaded on {predictor._device}")
        print(f"[5/7] Building strategy '{strategy_name}'...")
        strategy = _build_strategy(config, predictor)

        print(f"[6/7] Running backtest...")
        bt_cfg = config.get("backtest", {})
        initial_cash = bt_cfg.get("initial_cash", 10_000)
        print(f"       cash=${initial_cash:,.0f} | commission={bt_cfg.get('commission', 0.00007)} "
              f"| leverage={bt_cfg.get('leverage', 50.0)}x")
        results = run_backtest(
            strategy=strategy,
            h1=h1, d1=d1, w1=w1,
            initial_cash=initial_cash,
            commission=bt_cfg.get("commission", 0.00007),
            leverage=bt_cfg.get("leverage", 50.0),
            cooldown_bars=config["strategy"]["params"].get("cooldown_bars", 6),
        )

        # Compute extra metrics
        print(f"[7/7] Computing metrics and saving results...")
        extra = compute_metrics(results["equity_curve"], results["trade_results"])
        all_metrics = {**results["metrics"], **extra}

        # Save results
        (exp_path / "results.json").write_text(
            json.dumps(all_metrics, indent=2, default=str) + "\n"
        )

        # Update registry
        registry.complete_entry(entry, all_metrics, conclusion="")
        registry.save_registry(reg)

        # Generate reports
        reports_dir = write_reports(reg)

        print(f"\n{'='*50}")
        print(f" Experiment {exp_id} completed")
        print(f"{'='*50}")
        print(f"  Sharpe:        {all_metrics.get('sharpe')}")
        print(f"  Win rate:      {all_metrics.get('win_rate')}")
        print(f"  Profit factor: {all_metrics.get('profit_factor')}")
        print(f"  Max drawdown:  {all_metrics.get('max_drawdown_pct', 0):.2f}%")
        print(f"  Total trades:  {all_metrics.get('total_trades')}")
        print(f"  Net PnL:       ${all_metrics.get('net_pnl', 0):+,.2f}")
        print(f"  Results saved to {exp_path}")
        print(f"  Report:  {reports_dir / exp_id}.md")

        return entry

    except Exception as e:
        registry.fail_entry(entry, str(e))
        registry.save_registry(reg)
        (exp_path / "error.txt").write_text(traceback.format_exc())
        print(f"\nExperiment {exp_id} FAILED: {e}")
        raise
