"""Formatting of Telegram messages with hashtags for native search."""

from __future__ import annotations


def fmt_prediction(
    *,
    strategy: str,
    symbol: str,
    timeframe: str,
    run_id_short: str,
    decision: str,
    features: dict,
    output: dict,
    ts: str | None = None,
) -> str:
    feat_str = "  ".join(f"{k}={v}" for k, v in features.items())
    out_str = "  ".join(f"{k}={v}" for k, v in output.items())
    head = f"🔮 #prediction #{strategy} #{symbol} #{timeframe} #run_{run_id_short}"
    body = []
    if ts:
        body.append(f"[{ts}]")
    body.append(f"ML output: {out_str}")
    body.append(f"Decision: {decision}")
    if feat_str:
        body.append(feat_str)
    return head + "\n\n" + "\n".join(body)


def fmt_order_open(
    *,
    strategy: str,
    symbol: str,
    run_id_short: str,
    ticket: int,
    side: str,
    entry: float,
    sl: float | None,
    tp: float | None,
) -> str:
    head = (
        f"🟢 #order_open #{side} #{strategy} #{symbol} #run_{run_id_short} #ticket_{ticket}"
    )
    lines = [f"Entry: {entry:.5f}"]
    if sl is not None:
        lines.append(f"SL: {sl:.5f}")
    if tp is not None:
        lines.append(f"TP: {tp:.5f}")
    if sl is not None and tp is not None and entry != sl:
        rr = abs(tp - entry) / abs(entry - sl)
        lines.append(f"R:R = 1:{rr:.2f}")
    return head + "\n\n" + "\n".join(lines)


def fmt_order_close(
    *,
    strategy: str,
    symbol: str,
    run_id_short: str,
    ticket: int,
    side: str,
    held: str,
    exit_price: float,
    pnl_usd: float,
    pnl_pips: float,
    reason: str,
) -> str:
    head = (
        f"🔴 #order_close #{reason} #{side} #{strategy} #{symbol} "
        f"#run_{run_id_short} #ticket_{ticket}"
    )
    sign = "+" if pnl_usd >= 0 else ""
    lines = [
        f"Held: {held}",
        f"Exit: {exit_price:.5f}",
        f"P&L: {sign}${pnl_usd:.2f} ({sign}{pnl_pips:.1f} pips)",
    ]
    return head + "\n\n" + "\n".join(lines)
