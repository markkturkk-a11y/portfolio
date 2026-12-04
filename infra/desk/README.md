# Crypto bot desk: watchdog, kill switch and exchange layer

From late August to early October 2026 a desk of more than 25 small programs ran unattended, each a single file.
From 1 September they ran on a Linux server, one systemd service each. Among them were about ten trading bots on
a Bybit demo account, paper-trading candidates, signal detectors and data collectors. This folder holds the
infrastructure that kept them in check. The bots themselves are not published.

In the bots' names, `live` means the bot placed orders on the Bybit demo account (the only trading endpoint in
`bybit_api.py` is `api-demo.bybit.com`), and `paper` means it recorded simulated trades without placing orders.

[Back to the trading branch](../../README.md)

| File | What it does |
|---|---|
| `watchdog.py` | watches the account and the bots; if equity falls 45% from its peak it stops every trading bot, closes all positions and leaves a flag file that keeps them down until a person removes it |
| `deploy/systemd/` | the service templates, including `killswitch-guard.conf`, which stops systemd from restarting a bot while the kill flag exists |
| `bybit_api.py` | the shared, signed Bybit API layer used by every bot, including maker execution |
| `alerts.py`, `deploy/server_health.py` | Telegram alerts with throttling (the same warning at most every few hours; critical alerts always go through) and a server health check |
| `dsr.py` | the deflated Sharpe ratio, so that a strategy chosen from many is judged against the number of tries |
| `volbars.py` | volume and dollar bars |
| `docs/rejected-hypotheses.md` | the desk's research log: 46 rejected hypotheses in one table, with the reason each one died |

One lesson is recorded in the git history of the private repository. On Windows the watchdog owned the bot
processes, so the kill switch worked. After the move to the Linux server, systemd would have restarted the bots
15 seconds after a kill. This was found and fixed on the day of the move, 1 September 2026: the watchdog now stops
the trading bots' services itself, and `killswitch-guard.conf` keeps them from starting while the flag exists.

## Tests

```bash
pip install numpy pytest
python -m pytest infra/desk/tests -q        # 18 passed: kill switch, deflated Sharpe, bar builder
```

`tests/test_watchdog.py` tests the kill switch offline. `bybit_api.py` reads its keys from `bybit_demo.env` at import
time, and that file is not part of this public copy, so the test replaces `bybit_api` and `alerts` with stubs and
monkeypatches every function that would touch the exchange. It feeds the equity path 100, 120, 66 and checks that
the switch fires at a 45% drawdown from the 120 peak, that 67.2 (44%) does not fire it, that the drawdown is measured
from the peak and not the start, that the peak survives a save and reload of the state file, that an API outage
keeps the peak, and that only the trading bots are stopped while the collectors keep running.

## What changed for this public copy

- Comments and messages were translated from Russian, and three comments were shortened to leave out the desk's
  sizing settings.
- One fix, found by `tests/test_watchdog.py`: in floating point 1 − 66/120 is 0.44999999999999996, so a drawdown of
  exactly 45% did not fire the switch. `risk_audit` now compares with a tolerance of 10<sup>−9</sup>. The code that
  ran on the desk had the bug; a drawdown even slightly past 45% (for example 1 − 65.9/120 = 0.4508) fired it.
- `tests/test_watchdog.py` was added.

The rest of the code is unchanged.
