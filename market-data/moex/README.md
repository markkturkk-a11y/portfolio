# Moscow Exchange market-data collector

`moexdata` collects the full trade history of the Moscow Exchange, candles and reference data from its public
ISS API, and order-book history from a third-party archive, and checks every downloaded day against the
exchange's own daily totals. Built from 26 September to 8 October 2026: about 16,000 lines in the package, plus
tests and tools.

[Back to the trading branch](../../README.md)

## How it works

- One task is one Parquet file. Tasks live in a SQLite queue (write-ahead log mode) and run in three rate-limited
  lanes, so a long backfill can stop and resume at any point (`moexdata/state.py`, `runner.py`, `store.py`).
- A DuckDB catalog exposes everything collected as SQL views (`catalog.py`).
- Sources: the anonymous ISS API, the paid AlgoPack API (token read from a local `.env`, never committed), the
  exchange's FTP archive of futures trades (`forts_archive.py`), and QScalp history files (`qscalp.py`).
- `qscalp.py` is a hand-written decoder for QScalp's binary QSH version 4 format, which stores order-book and
  trade history from the exchange.
- `datasets/verify.py` checks ticks against the daily number of trades (`NUMTRADES`) and candles against daily
  volume within 0.1%; a day that does not match goes back into the queue.
- `live.py` polls the live order book; `tools/register_schedule.ps1` schedules the daily cycle on Windows.

## What the decision log records

The decision log has 29 entries, numbered D-001 to D-035 (numbers D-023 to D-029 were never used). Each explains a
design choice with the options that were rejected. The log stays in the private repository; three entries show the
kind of mistakes this collector catches:

- **D-030, a silent gap.** Empty tick days had been stored as "done, 0 rows" although the daily history showed
  trading on those days. An audit found 252 such days. The source itself did not serve ticks for several markets
  from January to June 2026. An empty day with trading in the daily history now triggers a second request, and
  the task is retried weekly instead of being marked done. A full page followed by an empty one is checked the
  same way, because it can be a false end of day. Test: `tests/test_ticks_offline.py`.
- **D-007a, free tick history.** The research found an undocumented anonymous ISS endpoint that serves the
  whole market's trades for a day. It overturned the project's own earlier note that free tick history did not
  exist.
- **D-035, a production incident.** After a network reset, the asyncio event loop on Windows (CPython 3.12,
  `ProactorEventLoop`) stopped waking up, and every request timed out for seven minutes. The fix re-arms the
  loop in place, replaces the connection pool after repeated network errors, and as a last resort exits so that
  the scheduler restarts the process. `tests/test_net_recovery.py` reproduces the failure on a real event loop.

## Tests

The tests are scripts with their own `main()`. They refuse to run outside a scratch folder whose path contains
`agent_tests`, so that a test can never write into a real data store. `tests/conftest.py` keeps pytest from
collecting the scripts, and `tests/test_offline_scripts.py` runs the two offline ones as subprocesses, each in a
fresh `agent_tests` folder:

```bash
pip install -e "market-data/moex[test]"
python -m pytest market-data/moex/tests -q                                               # 2 passed
python market-data/moex/tests/test_ticks_offline.py   --root /tmp/agent_tests/ticks     # the same, directly
python market-data/moex/tests/test_runner_offline.py  --root /tmp/agent_tests/runner
```

The pytest run is what CI does. The others call the live exchange API, need the paid AlgoPack token, read a local mirror of
the exchange's FTP archive, or exercise the Windows event loop (`test_net_recovery.py`), so they are run by hand.

## Not included

No market data. The decision log and the design notes stay in the private repository: they are working documents,
mostly in Russian, written with the AI coding agents I directed, and this README summarises the parts that matter
here. Comments in the code still cite them by name and section, for example `BACKFILL_PLAN §6.4`.

For this public copy the few Russian phrases left in code comments were translated, local paths in eight tests and
in `tools/iss.py` were replaced with placeholders, the private repository's folder names in comments and in one
error message (`moexdata/config.py`, `moexdata/http.py`, `tools/iss.py`, `tools/register_schedule.ps1`) were changed
to this layout (`market-data/.env`), and one comment in `tools/mirror_moex_ftp.py` about how the
archive is served was shortened. In the tests, docstrings and comments that described the development set-up were
reworded and the default scratch paths shortened to `<home>\AppData\Local\Temp\agent_tests\...`;
`tests/conftest.py` and `tests/test_offline_scripts.py` were added. The code is otherwise unchanged.
