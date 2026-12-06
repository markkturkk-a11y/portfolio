"""Generate markdown reports for experiments.

Creates per-experiment .md files and an INDEX.md with a summary table.
All reports go to experiments/reports/.
"""

from __future__ import annotations

from pathlib import Path

import yaml

from . import registry


REPORTS_DIR = registry.EXPERIMENTS_DIR / "reports"


def _fmt(value, fmt: str = "", fallback: str = "—") -> str:
    if value is None:
        return fallback
    return f"{value:{fmt}}"


def generate_experiment_report(entry: dict) -> str:
    """Generate markdown report for a single experiment."""
    m = entry.get("metrics", {})
    config = entry.get("config", {})
    strat_params = config.get("strategy", {}).get("params", {})
    model_params = config.get("model", {}).get("params", {})
    bt_cfg = config.get("backtest", {})

    lines = [
        f"# {entry['id']} — {entry.get('hypothesis', '')}",
        "",
        f"**Date:** {entry.get('date', '')[:10]}  ",
        f"**Status:** {entry.get('status', '')}  ",
        f"**Parent:** {entry.get('parent') or 'none (baseline)'}  ",
        f"**Git:** {entry.get('git_commit', '')}  ",
        f"**Config hash:** {entry.get('config_hash', '')}  ",
        f"**Data:** `experiments/{entry['id']}/`",
        "",
    ]

    if entry.get("status") == "done":
        lines.extend([
            "## Results",
            "",
            "| Metric | Value |",
            "|--------|-------|",
            f"| Net PnL | ${m.get('net_pnl', 0):+,.2f} |",
            f"| Final value | ${m.get('final_value', 0):,.2f} |",
            f"| Sharpe | {_fmt(m.get('sharpe'), '.2f')} |",
            f"| Win rate | {_fmt(m.get('win_rate'), '.0%')} |",
            f"| Profit factor | {_fmt(m.get('profit_factor'), '.2f')} |",
            f"| Max drawdown | {_fmt(m.get('max_drawdown_pct'), '.2f')}% |",
            f"| Avg drawdown | {_fmt(m.get('avg_drawdown_pct'), '.2f')}% |",
            f"| Total trades | {m.get('total_trades', 0)} |",
            f"| Won / Lost | {m.get('won', 0)} / {m.get('lost', 0)} |",
            f"| Avg win | ${m.get('avg_win', 0):+,.2f} |",
            f"| Avg loss | ${m.get('avg_loss', 0):+,.2f} |",
            f"| Best trade | ${m.get('best_trade', 0):+,.2f} |",
            f"| Worst trade | ${m.get('worst_trade', 0):+,.2f} |",
            f"| Win streak | {m.get('win_streak_max', 0)} |",
            f"| Loss streak | {m.get('loss_streak_max', 0)} |",
            "",
        ])

    lines.extend([
        "## Strategy parameters",
        "",
        "```yaml",
        yaml.dump(strat_params, default_flow_style=False).strip(),
        "```",
        "",
        "## Model",
        "",
        f"- **Name:** {config.get('model', {}).get('name', '')}",
    ])
    for k, v in model_params.items():
        lines.append(f"- **{k}:** {v}")

    lines.extend([
        "",
        "## Backtest settings",
        "",
        f"- **Initial cash:** ${bt_cfg.get('initial_cash', 10000):,.0f}",
        f"- **Commission:** {bt_cfg.get('commission', 0.00007)}",
        f"- **Leverage:** {bt_cfg.get('leverage', 50.0)}x",
        "",
    ])

    conclusion = entry.get("conclusion")
    if conclusion:
        lines.extend([
            "## Conclusion",
            "",
            conclusion,
            "",
        ])

    return "\n".join(lines) + "\n"


def generate_index(reg: list[dict] | None = None) -> str:
    """Generate INDEX.md with summary table of all experiments."""
    if reg is None:
        reg = registry.load_registry()

    if not reg:
        return "# Experiment Index\n\nNo experiments yet.\n"

    lines = [
        "# Experiment Index",
        "",
        "| ID | Date | Hypothesis | Sharpe | WR | PF | DD% | Trades | Net PnL | Status |",
        "|-----|------|-----------|--------|-----|-----|------|--------|---------|--------|",
    ]

    for e in reg:
        m = e.get("metrics", {})
        hyp = e.get("hypothesis", "")
        if len(hyp) > 45:
            hyp = hyp[:42] + "..."

        parent = f" ← {e['parent']}" if e.get("parent") else ""
        link = f"[{e['id']}]({e['id']}.md)"

        lines.append(
            f"| {link} | {e.get('date', '')[:10]} "
            f"| {hyp}{parent} "
            f"| {_fmt(m.get('sharpe'), '.2f')} "
            f"| {_fmt(m.get('win_rate'), '.0%')} "
            f"| {_fmt(m.get('profit_factor'), '.2f')} "
            f"| {_fmt(m.get('max_drawdown_pct'), '.1f')} "
            f"| {m.get('total_trades', '—')} "
            f"| {_fmt(m.get('net_pnl'), '+,.0f', '—')} "
            f"| {e.get('status', '')} |"
        )

    lines.append("")
    return "\n".join(lines) + "\n"


def write_reports(reg: list[dict] | None = None) -> Path:
    """Write all reports: per-experiment .md files + INDEX.md."""
    if reg is None:
        reg = registry.load_registry()

    REPORTS_DIR.mkdir(parents=True, exist_ok=True)

    for entry in reg:
        report = generate_experiment_report(entry)
        (REPORTS_DIR / f"{entry['id']}.md").write_text(report)

    index = generate_index(reg)
    index_path = REPORTS_DIR / "INDEX.md"
    index_path.write_text(index)

    return REPORTS_DIR
