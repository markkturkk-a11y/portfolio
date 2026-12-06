"""Visualization module — plotly charts for backtest results and forecasts.

This is a thin wrapper; the heavy plotting logic from the old statistics.py
will be migrated here incrementally.
"""

from __future__ import annotations

import numpy as np
import pandas as pd
import plotly.graph_objects as go
from plotly.subplots import make_subplots


def plot_equity_curve(equity_curve: list[tuple], output_path: str = "equity.html") -> None:
    """Plot equity curve with drawdown panel."""
    if not equity_curve:
        return

    dates = [e[0] for e in equity_curve]
    values = [e[1] for e in equity_curve]

    eq_arr = np.array(values)
    peak = np.maximum.accumulate(eq_arr)
    dd_pct = (peak - eq_arr) / peak * 100

    fig = make_subplots(
        rows=2, cols=1, shared_xaxes=True,
        row_heights=[0.7, 0.3], vertical_spacing=0.03,
        subplot_titles=("Equity Curve", "Drawdown %"),
    )

    fig.add_trace(go.Scatter(
        x=dates, y=values, mode="lines",
        line=dict(color="#1976d2", width=1.5), name="Equity",
    ), row=1, col=1)
    fig.add_hline(y=values[0], line_dash="dash", line_color="gray", opacity=0.5, row=1, col=1)

    fig.add_trace(go.Scatter(
        x=dates, y=dd_pct, fill="tozeroy",
        fillcolor="rgba(239, 83, 80, 0.3)",
        line=dict(color="#ef5350", width=1), name="Drawdown",
    ), row=2, col=1)

    fig.update_layout(
        template="plotly_dark", height=600,
        margin=dict(l=60, r=30, t=50, b=30),
        font=dict(family="Menlo, monospace", size=11),
    )
    fig.update_yaxes(title_text="Equity ($)", row=1, col=1)
    fig.update_yaxes(title_text="DD %", autorange="reversed", row=2, col=1)

    fig.write_html(output_path)
