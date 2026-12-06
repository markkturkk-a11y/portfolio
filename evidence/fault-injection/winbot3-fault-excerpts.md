# Fault injection on a fake MetaTrader 5 terminal

Excerpts from `WinBot3/tests/race3_v2.log` and `basket3_v2.log` in the private research repository, translated
from Russian. A fake terminal replayed prices and injected two faults that real terminals produce: order
cancellations that arrive late, and closing deals that appear in the trade history only after a delay. Each
test ran the bot's code before and after the fix.

## Order race (position limit 6)

```
=== version "before the fix"
  occupied slot: orders sent 1; with six positions open, sent 2; normal case: 4 accepted, after the fifth 5 pending
  full run with late cancellations: {late cancellations: 158, max positions: 8, max pending: 6, requests: 326, accounting matches: True}

=== version "after the fix"
  OK   occupied slot: no repeat order sent | 0
  OK   six positions: no new orders sent | 0
  OK   normal case: 4 orders accepted into free slots, the fifth above the limit rejected | (4, 4)
  OK   full run with late cancellations: never more than 6 positions | {late cancellations: 97, max positions: 6, max pending: 6, requests: 203, accounting matches: True}

RESULT: ALL CHECKS PASSED
```

## Late trade history (basket profit accounting)

```
closing deals appear in the history after 2 requests:
  before the fix: {rounds: 37, closes: 37, max basket accounting error: 496.76, closes with an error: 36, ...}
  after the fix:  {rounds: 20, closes: 20, max basket accounting error: 0.0, closes with an error: 0, ...}
  OK   delay 2: before the fix the bot overstates the basket profit (error reproduced) | (36, 37, 496.76)
  OK   delay 2: after the fix the bot's basket profit matches the real one at every close | (20, 0.0)
  OK   delay 2: after the fix, the same rounds, trades and total as with no delay

closing deals appear in the history after 5 requests:
  before the fix: {max basket accounting error: 399.41, closes with an error: 34 of 36, ...}
  after the fix:  {max basket accounting error: 0.0, closes with an error: 0 of 20, ...}

RESULT: ALL CHECKS PASSED
```

The general-purpose fake terminal used for the NautilusTrader adapter is published in full, with its 22 checks,
in [`infra/mt5-adapter`](../../infra/mt5-adapter).
