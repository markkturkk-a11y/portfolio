# Evidence

Records copied from the private research repository where the code itself stays private.

[Back to the trading branch](../README.md)

| File or folder | What it shows |
|---|---|
| [`tick-parity/`](tick-parity) | WinBot6 and the simulator agreed on the final total and counts of trades (1,543), stops (434), baskets (303) and daily stops (10) across 94,675,136 ticks. The excerpt reports aggregate comparisons |
| [`fault-injection/`](fault-injection) | a fake terminal exposed two real bugs: an order race that let 8 positions open under a limit of 6, and late trade history that misstated a basket's profit by up to 496.76 in account currency; both tests pass after the fix |
| [`lightgbm-switcher.md`](lightgbm-switcher.md) | what the LightGBM "switcher" in a gold bot decides (normal trading, one position or a pause), and the check of the bot's switcher code against the research |
| [`filter-trained-on-44-trades/`](filter-trained-on-44-trades) | how an in-sample backtest justified a bot, and how other backtests in the same folder already contradicted it |
| [`figures/`](figures) | the branch's two charts and [`make_figures.py`](figures/make_figures.py), which draws them from the sweep outputs committed in [`research/sweep/xlab/out`](../research/sweep/xlab/out) (run `python evidence/figures/make_figures.py`) |

## The filter trained on 44 trades

In July 2026 an XGBoost filter was trained on 44 trades from a MetaTrader 5 account and judged on a two-year
backtest that included the period it was trained on. The trade file does not record the account type; all bots ran
on demo accounts.
`final_report.json` showed the profit factor rising from 2.17 to 3.04 with the filter. Two other backtests in the
same folder told a different story: `backtest_2year_report.json` shows the filter removing 819 trades and $81,476
of profit (its profit factor rose from 2.33 to 2.55), and `backtest_compare_report.json` shows the profit factor
falling from 0.97 to 0.77.
`backtest_chronos_result.json`, the backtest behind a second bot, contains zero trades.

`final_report.json` and `final_report_v2.json` are cut down to the trade count, win rate, profit factor, net profit
and Sharpe ratio of the base strategy and of the filtered one, which both files now label `xgb_filter`. The feature
importances, the filter's threshold and the other sections were removed. `final_report.json` computes the Sharpe
ratio per trade and scales it by the number of trades per year (11.37 and 9.00), which overstates it.
`final_report_v2.json` repeats the two runs on a $10,000 account and takes the Sharpe ratio from daily returns
(4.92 and 4.08).
