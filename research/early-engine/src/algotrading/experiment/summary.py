"""Generate human-readable experiment summary from registry."""

from __future__ import annotations

from pathlib import Path

from . import registry


def generate_summary(output_path: str | Path | None = None) -> str:
    """Generate a markdown summary table of all experiments.

    Returns the markdown string and optionally writes to file.
    """
    reg = registry.load_registry()
    if not reg:
        return "No experiments recorded yet.\n"

    lines = [
        "# Experiment Summary",
        "",
        "| ID | Date | Hypothesis | Sharpe | WR | PF | Net PnL | Status |",
        "|-----|------|-----------|--------|------|------|---------|--------|",
    ]

    for e in reg:
        m = e.get("metrics", {})
        sharpe = f"{m['sharpe']:.2f}" if m.get("sharpe") is not None else "—"
        wr = f"{m['win_rate']:.0%}" if m.get("win_rate") is not None else "—"
        pf = f"{m['profit_factor']:.2f}" if m.get("profit_factor") is not None else "—"
        pnl = f"${m['net_pnl']:+,.0f}" if m.get("net_pnl") is not None else "—"
        status = {"done": "done", "failed": "FAILED", "running": "running..."}.get(
            e.get("status", ""), e.get("status", "")
        )
        date = e.get("date", "")[:10]
        hyp = e.get("hypothesis", "")
        if len(hyp) > 50:
            hyp = hyp[:47] + "..."

        parent_tag = f" (from {e['parent']})" if e.get("parent") else ""

        lines.append(
            f"| {e['id']} | {date} | {hyp}{parent_tag} | {sharpe} | {wr} | {pf} | {pnl} | {status} |"
        )

    # Conclusions section
    concluded = [e for e in reg if e.get("conclusion") and e["status"] == "done"]
    if concluded:
        lines.extend(["", "## Conclusions", ""])
        for e in concluded:
            lines.append(f"**{e['id']}**: {e['conclusion']}")

    md = "\n".join(lines) + "\n"

    if output_path:
        Path(output_path).write_text(md)

    return md
