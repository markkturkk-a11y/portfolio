from __future__ import annotations

import backtrader as bt
import numpy as np
import pandas as pd

from ..strategy.base import BaseStrategy, SignalDirection


class BtStrategyAdapter(bt.Strategy):
    """Adapts our BaseStrategy to backtrader's interface."""

    params = (
        ("trading_strategy", None),  # BaseStrategy instance
        ("d1_df", None),
        ("w1_df", None),
        ("h1_df", None),
        ("cooldown_bars", 6),
    )

    def __init__(self):
        self.dataclose = self.datas[0].close
        self.last_trade_bar = -999
        self.trade_log: list[dict] = []
        self.trade_results: list[dict] = []
        self.equity_curve: list[tuple] = []
        self.peak_equity = self.broker.getvalue()
        self._bar_count = 0

    def notify_trade(self, trade):
        if trade.isclosed:
            self.trade_results.append({
                "pnl": trade.pnlcomm,
                "bars": trade.barclose - trade.baropen,
            })

    def next(self):
        equity = self.broker.getvalue()
        dt = self.datas[0].datetime.datetime(0)
        self.equity_curve.append((dt, equity))
        if equity > self.peak_equity:
            self.peak_equity = equity
        self._bar_count += 1

        if self.position:
            return
        if len(self) - self.last_trade_bar < self.p.cooldown_bars:
            return

        h1_closes = np.array(self.dataclose.get(ago=0, size=min(len(self), 8192)))

        try:
            atr = self.p.h1_df.loc[dt, "atr"]
        except KeyError:
            atr = None

        market_state = {
            "datetime": dt,
            "close": self.dataclose[0],
            "equity": equity,
            "atr": atr,
            "h1_closes": h1_closes,
            "d1_df": self.p.d1_df,
            "w1_df": self.p.w1_df,
        }

        signal = self.p.trading_strategy.on_bar(market_state)

        if signal.direction == SignalDirection.HOLD:
            return

        if signal.direction == SignalDirection.BUY:
            self.buy_bracket(
                size=signal.size, limitprice=signal.take_profit, stopprice=signal.stop_loss
            )
        else:
            self.sell_bracket(
                size=signal.size, limitprice=signal.take_profit, stopprice=signal.stop_loss
            )

        self.last_trade_bar = len(self)
        self.trade_log.append({
            "dt": dt,
            "price": self.dataclose[0],
            "sl": signal.stop_loss,
            "tp": signal.take_profit,
            "direction": signal.direction.value,
            "size": signal.size,
            "metadata": signal.metadata,
        })


def run_backtest(
    strategy: BaseStrategy,
    h1: pd.DataFrame,
    d1: pd.DataFrame,
    w1: pd.DataFrame,
    initial_cash: float = 10_000.0,
    commission: float = 0.00007,
    leverage: float = 50.0,
    cooldown_bars: int = 6,
) -> dict:
    """Run a backtest and return structured results.

    Returns:
        dict with keys: metrics, trades, equity_curve, analyzer_data.
    """
    cerebro = bt.Cerebro()
    cerebro.addstrategy(
        BtStrategyAdapter,
        trading_strategy=strategy,
        d1_df=d1,
        w1_df=w1,
        h1_df=h1,
        cooldown_bars=cooldown_bars,
    )
    cerebro.adddata(bt.feeds.PandasData(dataname=h1))
    cerebro.broker.setcash(initial_cash)
    cerebro.broker.setcommission(commission=commission, leverage=leverage)
    cerebro.addanalyzer(bt.analyzers.SharpeRatio, _name="sharpe", riskfreerate=0.0)
    cerebro.addanalyzer(bt.analyzers.DrawDown, _name="drawdown")
    cerebro.addanalyzer(bt.analyzers.TradeAnalyzer, _name="trades")

    results = cerebro.run()
    bt_strat = results[0]

    sharpe_analysis = bt_strat.analyzers.sharpe.get_analysis()
    dd_analysis = bt_strat.analyzers.drawdown.get_analysis()
    ta = bt_strat.analyzers.trades.get_analysis()

    total_trades = ta.get("total", {}).get("total", 0)
    won = ta.get("won", {}).get("total", 0)
    lost = ta.get("lost", {}).get("total", 0)
    total_closed = won + lost

    gross_win = abs(ta.get("won", {}).get("pnl", {}).get("total", 0))
    gross_loss = abs(ta.get("lost", {}).get("pnl", {}).get("total", 1))

    metrics = {
        "initial_cash": initial_cash,
        "final_value": cerebro.broker.getvalue(),
        "net_pnl": cerebro.broker.getvalue() - initial_cash,
        "sharpe": sharpe_analysis.get("sharperatio"),
        "max_drawdown_pct": dd_analysis.get("max", {}).get("drawdown", 0),
        "total_trades": total_trades,
        "won": won,
        "lost": lost,
        "win_rate": won / total_closed if total_closed > 0 else None,
        "avg_win": ta.get("won", {}).get("pnl", {}).get("average", 0),
        "avg_loss": ta.get("lost", {}).get("pnl", {}).get("average", 0),
        "profit_factor": gross_win / gross_loss if gross_loss > 0 else None,
    }

    return {
        "metrics": metrics,
        "trades": bt_strat.trade_log,
        "trade_results": bt_strat.trade_results,
        "equity_curve": bt_strat.equity_curve,
    }
