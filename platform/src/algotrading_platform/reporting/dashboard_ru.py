"""Russian-language HTML backtest dashboard (Plotly).

Replaces QuantStats. Does what `algotrading_ml/statistics.py` did in the early engine
(`algotrading_ml`, published as `research/early-engine`):
- equity curve on real trade dates (not on the UNIX epoch as with QS)
- drawdown panel
- BUY/SELL/close markers
- a small table of key metrics

Не зависит от Nautilus — принимает уже готовые dataclass'ы из runner'а.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class Trade:
    """Одна закрытая сделка для дашборда. Все timestamps — UTC datetime."""
    ts_opened: datetime
    ts_closed: datetime
    side: str             # "BUY" | "SELL"
    avg_px_open: float
    avg_px_close: float
    realized_pnl: float
    quantity: float


def write_dashboard(
    *,
    out_path: Path,
    trades: list[Trade],
    starting_balance: float,
    metrics: dict[str, Any],
    title: str,
) -> Path | None:
    """Сформировать HTML с панелями Equity / Drawdown / список сделок.

    Args:
        out_path: куда писать .html
        trades: закрытые сделки в хронологическом порядке
        starting_balance: для построения equity curve
        metrics: dict из runs.metrics — для блока с цифрами в заголовке
        title: текст заголовка
    """
    if not trades:
        # Пустой бэктест — рисуем заглушку чтобы пользователь не получил битый файл
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(
            f"<html><body><h1>{title}</h1><p>Сделок не было.</p></body></html>",
            encoding="utf-8",
        )
        return out_path

    try:
        import plotly.graph_objects as go
        from plotly.subplots import make_subplots
    except ImportError:
        return None

    # ─── Equity curve по реальным датам закрытий ─────────────────────────
    trades_sorted = sorted(trades, key=lambda t: t.ts_closed)
    eq_dates = [trades_sorted[0].ts_opened] + [t.ts_closed for t in trades_sorted]
    eq_values = [starting_balance]
    running = starting_balance
    for t in trades_sorted:
        running += t.realized_pnl
        eq_values.append(running)

    # ─── Drawdown ────────────────────────────────────────────────────────
    peak = eq_values[0]
    dd_values = []
    for v in eq_values:
        peak = max(peak, v)
        dd_values.append((v - peak) / peak * 100 if peak > 0 else 0.0)

    # ─── Маркеры сделок ──────────────────────────────────────────────────
    buy_dates = [t.ts_opened for t in trades_sorted if t.side == "BUY"]
    buy_prices = [t.avg_px_open for t in trades_sorted if t.side == "BUY"]
    sell_dates = [t.ts_opened for t in trades_sorted if t.side == "SELL"]
    sell_prices = [t.avg_px_open for t in trades_sorted if t.side == "SELL"]

    # ─── Hover-текст для маркеров ─────────────────────────────────────────
    def _hover_text(t: Trade, idx: int) -> str:
        result = "ПРИБЫЛЬ" if t.realized_pnl > 0 else "УБЫТОК"
        return (
            f"<b>#{idx + 1} {t.side}</b><br>"
            f"Открытие: {t.ts_opened:%Y-%m-%d %H:%M:%S} @ {t.avg_px_open:.5f}<br>"
            f"Закрытие: {t.ts_closed:%Y-%m-%d %H:%M:%S} @ {t.avg_px_close:.5f}<br>"
            f"Объём: {t.quantity:,.4f}<br>"
            f"P&L: {t.realized_pnl:+,.2f} ({result})"
        )

    buy_hover = [_hover_text(t, i) for i, t in enumerate(trades_sorted) if t.side == "BUY"]
    sell_hover = [_hover_text(t, i) for i, t in enumerate(trades_sorted) if t.side == "SELL"]

    fig = make_subplots(
        rows=3, cols=1, shared_xaxes=True,
        row_heights=[0.45, 0.30, 0.25],
        vertical_spacing=0.04,
        subplot_titles=(
            "Цены входов в сделки",
            "Equity curve (динамика капитала)",
            "Drawdown (просадка от пика, %)",
        ),
    )

    # Panel 1: trade entry markers
    if buy_dates:
        fig.add_trace(go.Scatter(
            x=buy_dates, y=buy_prices, mode="markers",
            marker=dict(symbol="triangle-up", size=10, color="#26a69a",
                        line=dict(width=1, color="black")),
            name="BUY", text=buy_hover, hoverinfo="text",
        ), row=1, col=1)
    if sell_dates:
        fig.add_trace(go.Scatter(
            x=sell_dates, y=sell_prices, mode="markers",
            marker=dict(symbol="triangle-down", size=10, color="#ef5350",
                        line=dict(width=1, color="black")),
            name="SELL", text=sell_hover, hoverinfo="text",
        ), row=1, col=1)

    # Panel 2: equity curve
    fig.add_trace(go.Scatter(
        x=eq_dates, y=eq_values,
        mode="lines", line=dict(color="#1976d2", width=2),
        fill="tonexty", fillcolor="rgba(25, 118, 210, 0.1)",
        name="Equity", showlegend=False,
        hovertemplate="<b>%{x|%Y-%m-%d}</b><br>%{y:,.2f}$<extra></extra>",
    ), row=2, col=1)
    fig.add_hline(
        y=starting_balance, line_dash="dash", line_color="gray",
        opacity=0.5, row=2, col=1,
        annotation_text=f"Старт {starting_balance:,.0f}$",
        annotation_position="bottom right",
    )

    # Panel 3: drawdown
    fig.add_trace(go.Scatter(
        x=eq_dates, y=dd_values,
        mode="lines", line=dict(color="#ef5350", width=1),
        fill="tozeroy", fillcolor="rgba(239, 83, 80, 0.3)",
        name="DD", showlegend=False,
        hovertemplate="<b>%{x|%Y-%m-%d}</b><br>%{y:.2f}%<extra></extra>",
    ), row=3, col=1)

    # Layout
    ts = metrics.get("trade_stats") or {}
    net_pnl = metrics.get("net_pnl") or 0.0
    sharpe = metrics.get("sharpe") or 0.0
    win_rate = (ts.get("win_rate") or 0.0) * 100
    pf = ts.get("profit_factor") or 0.0
    max_dd = metrics.get("max_drawdown_pct") or 0.0

    summary = (
        f"<span style='color:#1976d2'><b>{title}</b></span> | "
        f"P&L: <b style='color:{'green' if net_pnl >= 0 else 'red'}'>{net_pnl:+,.2f}$</b> | "
        f"Sharpe: <b>{sharpe:.3f}</b> | "
        f"Win rate: <b>{win_rate:.1f}%</b> | "
        f"Profit Factor: <b>{pf:.3f}</b> | "
        f"Max DD: <b style='color:red'>{max_dd:.1f}%</b> | "
        f"Сделок: <b>{len(trades_sorted)}</b>"
    )

    fig.update_layout(
        title=dict(text=summary, font=dict(size=14)),
        template="plotly_white",
        height=900,
        margin=dict(l=60, r=30, t=80, b=40),
        hovermode="x unified",
        font=dict(family="Menlo, monospace", size=11),
        legend=dict(orientation="h", yanchor="bottom", y=1.01, xanchor="right", x=1),
    )

    fig.update_yaxes(title_text="Цена", row=1, col=1)
    fig.update_yaxes(title_text="Equity ($)", tickformat="$,.0f", row=2, col=1)
    fig.update_yaxes(title_text="DD (%)", row=3, col=1)
    fig.update_xaxes(title_text="Дата", row=3, col=1)

    # Range selector на верхней панели
    fig.update_xaxes(
        rangeselector=dict(
            buttons=[
                dict(count=1, label="1М", step="month", stepmode="backward"),
                dict(count=3, label="3М", step="month", stepmode="backward"),
                dict(count=6, label="6М", step="month", stepmode="backward"),
                dict(count=1, label="1Г", step="year", stepmode="backward"),
                dict(label="Всё", step="all"),
            ],
            bgcolor="rgba(50,50,50,0.05)",
        ),
        row=1, col=1,
    )

    chart_html = fig.to_html(full_html=False, include_plotlyjs="cdn")
    table_html = _build_trades_table(trades_sorted)

    page = (
        "<!DOCTYPE html><html lang='ru'><head><meta charset='utf-8'>"
        f"<title>{title}</title>{_TABLE_CSS}</head><body>"
        f"{chart_html}{table_html}{_TABLE_JS}"
        "</body></html>"
    )

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(page, encoding="utf-8")
    return out_path


def _fmt_duration(seconds: float) -> str:
    """Compact human duration: 2д 03:14:05 / 03:14:05 / 14:05."""
    seconds = int(max(0, seconds))
    days, rem = divmod(seconds, 86400)
    h, rem = divmod(rem, 3600)
    m, s = divmod(rem, 60)
    if days:
        return f"{days}д {h:02d}:{m:02d}:{s:02d}"
    if h:
        return f"{h:02d}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"


def _build_trades_table(trades_sorted: list[Trade]) -> str:
    """Detailed per-trade table with second-precision timestamps. Losing trades
    are flagged so the CSS/JS can highlight and filter them."""
    rows = []
    for i, t in enumerate(trades_sorted):
        loss = t.realized_pnl < 0
        cls = "loss" if loss else "win"
        dur = _fmt_duration((t.ts_closed - t.ts_opened).total_seconds())
        pnl_color = "#c62828" if loss else "#2e7d32"
        rows.append(
            f"<tr class='{cls}'>"
            f"<td>{i + 1}</td>"
            f"<td>{t.side}</td>"
            f"<td>{t.ts_opened:%Y-%m-%d %H:%M:%S}</td>"
            f"<td>{t.ts_closed:%Y-%m-%d %H:%M:%S}</td>"
            f"<td>{dur}</td>"
            f"<td>{t.avg_px_open:,.5f}</td>"
            f"<td>{t.avg_px_close:,.5f}</td>"
            f"<td>{t.quantity:,.4f}</td>"
            f"<td style='color:{pnl_color};font-weight:600'>{t.realized_pnl:+,.2f}</td>"
            "</tr>"
        )
    n_loss = sum(1 for t in trades_sorted if t.realized_pnl < 0)
    return (
        "<div class='trades-wrap'>"
        "<div class='trades-head'>"
        f"<h3>Журнал сделок ({len(trades_sorted)}, из них убыточных {n_loss})</h3>"
        "<label class='loss-toggle'>"
        "<input type='checkbox' id='lossOnly' onchange='toggleLossOnly()'> "
        "только убыточные</label>"
        "</div>"
        "<table id='tradesTable'><thead><tr>"
        "<th>#</th><th>Сторона</th><th>Вход (UTC)</th><th>Выход (UTC)</th>"
        "<th>Длит.</th><th>Цена входа</th><th>Цена выхода</th><th>Объём</th><th>P&amp;L</th>"
        "</tr></thead><tbody>"
        + "".join(rows)
        + "</tbody></table></div>"
    )


_TABLE_CSS = """<style>
body{font-family:Menlo,monospace;margin:0;padding:0 16px 40px}
.trades-wrap{max-width:1100px;margin:24px auto 0}
.trades-head{display:flex;align-items:center;justify-content:space-between;gap:16px}
.trades-head h3{font-size:15px;margin:8px 0}
.loss-toggle{font-size:13px;cursor:pointer;user-select:none}
#tradesTable{border-collapse:collapse;width:100%;font-size:12px}
#tradesTable th,#tradesTable td{border:1px solid #e0e0e0;padding:4px 8px;text-align:right;white-space:nowrap}
#tradesTable th{background:#f5f5f5;position:sticky;top:0;text-align:center}
#tradesTable td:nth-child(2),#tradesTable td:nth-child(3),#tradesTable td:nth-child(4){text-align:left}
#tradesTable tr.loss td{background:#fdecea}
#tradesTable tr.win td{background:#fff}
#tradesTable tbody tr:hover td{background:#e3f2fd}
</style>"""

_TABLE_JS = """<script>
function toggleLossOnly(){
  var only=document.getElementById('lossOnly').checked;
  var rows=document.querySelectorAll('#tradesTable tbody tr');
  rows.forEach(function(r){
    r.style.display=(only && !r.classList.contains('loss'))?'none':'';
  });
}
</script>"""
