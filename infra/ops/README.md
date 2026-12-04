# Operations layer for the MetaTrader 5 demo bots

The code that let several bots run unattended on one MetaTrader 5 demo account in July and August 2026, with
every trade reported to Telegram. Every module except `features.py`, which came with the earlier bot code, was
specified and planned before it was written. The specs and plans were written with an AI coding assistant and stay
in the private repository. 105 tests.

[Back to the trading branch](../../README.md)

| Module | What it does |
|---|---|
| `telegram_client.py`, `trade_notifier.py`, `chart_renderer.py` | posts every opened and closed trade to Telegram with a price chart; a failed post never blocks trading |
| `hourly_stats_bot.py`, `trade_stats.py` | rebuilds each strategy's round trips from the broker's own deal history every two hours, with a full report every 24 hours, instead of trusting the bots' logs |
| `state_store.py` | per-account state written atomically, with a cross-process lock so bots on the same account cannot lose each other's updates |
| `mt5_connection.py`, `account_config.py` | one terminal per strategy; credentials come from environment variables or local files that are never committed |
| `data_collector.py` | resumable collector of one-minute bars that never records a bar before it has closed |
| `features.py`, `formatting.py`, `strategy_magics.py` | the two indicators drawn on the trade charts (the 20-bar EMA and the MACD histogram), message formatting, and the mapping from order tags to strategy lines |

The strategies themselves, their decision rules and their trained models are not here.

## Tests

```bash
pip install -r infra/ops/requirements.txt
python -m pytest infra/ops/tests -q
```

The MetaTrader5 package exists only for Windows. `tests/conftest.py` gives the tests a stub module and
`tests/msvcrt.py` emulates the Windows file lock with POSIX locks, so the suite, including the test that runs
real separate processes against the lock, also runs on Linux and macOS. The same `conftest.py` sends the log files
of the data collector and the trade notifier to a temporary folder, so a test run leaves nothing in the source tree.

## What changed for this public copy

- `features.py` is cut down to the two indicators the charts draw, with the same formulas. The private module also
  computed the other features of the XGBoost trade filter, about 30 in all.
- In the tests, account numbers and labels are placeholders, and the open positions and closed trades in
  `tests/test_trade_stats.py` are synthetic values instead of figures copied from the demo account. The example
  account file uses a placeholder number and label too.
- The one Russian word in the trade messages, "Итог", is now "Result" in `formatting.py` and its two tests.
- `requirements.txt` lists only what these modules and their tests need.
- `pytest.ini`, `tests/conftest.py` and `tests/msvcrt.py` were added so that the suite runs outside Windows.

The rest is the code of the private operations-layer branch as committed between 20 and 23 July 2026.
