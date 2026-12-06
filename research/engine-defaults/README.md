# How the backtesting engine and its defaults change a result

The same strategy can look profitable on one backtesting engine and lose money on another. These files are the
evidence for three cases: two from May to July 2026, when I moved my research from a simple bar engine to my own
research platform on the tick-level NautilusTrader engine, and one from September 2026, when the London Breakout
strategy was ported to NautilusTrader together with the MetaTrader 5 adapter.

[Back to the trading branch](../../README.md)

| Case | Simple engine | NautilusTrader | Evidence |
|---|---|---|---|
| One strategy (iFVG), EUR/USD hourly, May 2023 to February 2026, in the configuration that was ported (v31) | Sharpe 1.30, 150 trades | Sharpe −0.147 (30 trades) and −1.396 (57 trades) in two runs of the port with slightly different session windows | [`ifvg-v31-results.txt`](ifvg-v31-results.txt), [`nautilus-reports-index.md`](nautilus-reports-index.md) (the two `IFVGStrategy` rows) |
| A forecasting model run twice with identical parameters and no fixed random seed | | Sharpe 3.121 one time, 2.618 the next | [`nautilus-reports-index.md`](nautilus-reports-index.md) (LondonBreakoutChronosConfidence) |
| Fill rules | a limit order the next bar gaps through fills at that bar's open | it fills at the limit price | the London Breakout port: $66.1k on the simple engine against $54.5k on NautilusTrader for identical signals |

Both `IFVGStrategy` reports name the module `my_strategies.ifvg_v31`. The port made far fewer trades than the
original on the simple engine, so the change of sign comes from the port and the engine together; it cannot be put
down to fill rules alone. The best of the strategy's 1,728 grid configurations (v30, Sharpe 1.54 on 61 trades on the
simple engine, [`ifvg-grid-search-best-config.txt`](ifvg-grid-search-best-config.txt)) has no report in the
NautilusTrader index.

The index covers all 64 NautilusTrader reports collected by 17 July 2026. In every one of them slippage was set to
zero, another default that flatters a backtest. The individual reports, which list every trade, stay in the private
research repository; the platform's code is now public in [`platform`](../../platform).

The last row comes from the README of the London Breakout port, where the two engines produced the same 205 of
205 signals and differed only in how they filled orders.
