# NautilusTrader adapter for MetaTrader 5, with a fault-injecting fake terminal

An adapter that lets strategies written for the NautilusTrader engine trade through a MetaTrader 5 terminal, and
a fake terminal that reproduces the failures a real one produces. Built in September 2026 to move a backtested
strategy to a live terminal with the same code. 22 checks.

[Back to the trading branch](../../README.md)

## What it does

- `data.py`, `providers.py`: bars and ticks from the terminal, stamped at the bar's close in real UTC (the terminal
  reports broker server time; `common.py` converts it).
- `execution.py`, `gateway.py`: orders, brackets, modifications, cancels and position closes, with retries on
  requotes and on a refused filling mode, re-initialisation when the terminal link drops, and reconciliation of
  pending orders after a restart.
- `config.py`: `allow_real` is `False` by default. On connect, `execution.py` reads the account's trade mode and
  refuses to trade a real-money account unless that flag is set.
- `sandbox.py`: paper execution on live terminal data.
- `fake_terminal.py`: an in-memory MetaTrader 5 with fault switches: a dead terminal link (`ipc_down`), a lost
  broker connection, and forced return codes such as requotes and rejections for the next orders.

## The checks

`test_mt5_adapter.py` drives a small scripted strategy through the adapter against the fake terminal and checks
22 behaviours: modifying and cancelling entries and bracket legs, market brackets, closing a position after a
requote, a stop-loss hit, rejected orders, the lost terminal link, reduce-only closes, catching up missed bars,
tick-stream completeness, CFD and metal instruments, a restart with a pending order, and server-time conversion.

```bash
pip install -r infra/mt5-adapter/requirements.txt     # NautilusTrader 1.231.0 needs Python 3.12+
python infra/mt5-adapter/mt5_adapter/test_mt5_adapter.py   # exit code 0 = all checks passed
```

NautilusTrader 1.231.0 publishes Linux wheels for Python 3.12; CI runs the checks there. The latest CI run (Linux,
Python 3.12) passed 22 of 22. One earlier CI run failed check 10, and the cause was not confirmed (see below).

## What changed for this public copy

- No comments needed translating: the adapter's comments and messages were already in English in the private
  repository, and the adapter code is unchanged.
- `requirements.txt` no longer installs the `MetaTrader5` package, which is Windows-only and needed only to trade a
  real terminal (the line is kept as a comment), or `backtrader`, which only the private London Breakout strategy
  used.
- December 2026, `test_mt5_adapter.py`: check 10 (lost terminal link) failed once in CI with a rejected order. The
  gateway re-initialises the link at most once every 5 seconds, and a reconnect still inside that window is one
  thing that would cause the failure. The check now starts outside the 5-second window and prints the number of
  reconnects before the step. The cause of the one failure was not confirmed.
