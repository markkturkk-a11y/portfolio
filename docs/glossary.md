# Glossary

Terms used in this branch, in plain words.

[Back to the trading branch](../README.md)

| Term | Meaning |
|---|---|
| backtest | running a trading rule over past prices to see what it would have done |
| basis point (bp) | one hundredth of a percent; costs per trade here are 0.6 to 5 bp per side |
| buy-and-hold | buying the market (for example a stock index) and holding it; the simplest benchmark a strategy has to beat |
| demo account | a broker account that trades with virtual money at real market prices |
| deflated Sharpe ratio | a Sharpe ratio judged against the number of variants tried, so that the best of many random tries does not look like a discovery |
| design, validation and hold-out periods | the sweep's split of history: search may only look at 2005–2017, 2018–2021 is for checking the survivors, and 2022–2026 is kept for a final look |
| drawdown | how far account equity has fallen from its highest point, as a fraction of that peak |
| expectancy | the average result per trade, wins and losses together; the 71% audit gives it in pips |
| fake terminal | a stand-in for the MetaTrader 5 trading terminal that replays prices and can inject faults such as late cancellations, requotes and a dropped link |
| in-sample / out-of-sample | data a model was fitted on, and data it has never seen |
| kill switch | the watchdog's emergency stop: at a 45% drawdown it stops the trading bots, closes every position and blocks restarts until a person removes a flag file |
| look-ahead (leak) | a backtest using information that would not have been available at the moment of the decision |
| magic number | the tag MetaTrader 5 attaches to each order so that a bot can tell its own positions from another bot's |
| parity check | running the bot's code and the research simulator over the same data and comparing the final total and event counts. Matching counts alone cannot establish that every trade was identical |
| pip | the standard small price step of a currency pair, 0.0001 for EUR/USD |
| positive control | a test run on a case where the answer is known in advance, to show the test can find it |
| probabilistic Sharpe ratio | the probability that the true Sharpe ratio is above a benchmark, given how many returns were measured and how skewed and fat-tailed they are |
| profit factor | gross profit divided by gross loss; below 1 the strategy loses money |
| Sharpe ratio | average return divided by its volatility, scaled to a year; here computed from per-bar net returns |
| tick | one price update from the market |
| walk-forward test | testing a model only on a period after the data it was trained on, then moving the window forward and repeating |
| win rate | the share of trades that were winners (in the 71% audit, take-profit hits divided by take-profit plus stop-loss hits) |
