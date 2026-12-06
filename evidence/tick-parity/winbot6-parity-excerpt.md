# Tick-by-tick parity: gold bot vs research simulator

Excerpt from `WinBot6/tests/parity6.log` in the private research repository, translated from Russian. The bot's
decision code and the research simulator were each run over the same 94,675,136 ticks of gold prices. The
strategy's threshold and the money totals are redacted; the counts and the difference line are as logged.

```
research threshold [redacted], in the bot [redacted]              (the same value)
(A) lot multiplier: 0 of 1,000,000 random ticks disagreed
  (B) ticks 2,000,000 of 94,675,136   22 s
  ...
  (C) ticks 94,675,136 of 94,675,136   1379 s
(C) WinBot6 bot code: total [redacted], trades 1543, stops 434, baskets 303, daily stops 10
(C) DIFFERENCE in total 0.000000, trades 0, stops 0, baskets 0, daily stops 0 -> PARITY PASSED
```

The same check on WinBot7 (`parity7.log`) also ended with a difference of 0.000000 in the total, trades and stops
over 94,675,136 ticks; its intermediate check of the lot multiplier disagreed on 617,959 ticks without changing
any trade. Both bots' READMEs say they had not traded live and prescribe dry mode first, then a demo account; this
is a test of the code, not a trading result.
