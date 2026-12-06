# The LightGBM "switcher" in a gold bot

Excerpt from `WinBot8/README_RU.txt` in the private research repository, translated from Russian. WinBot8 is one
of the gold bots built in October 2026. Lines are quoted in their original order, with the lines between them left
out. The length of the block and the rule that defines a quiet market are redacted.

```
WinBot8: a gold + EURUSD bot for MetaTrader 5 (Bybit TradFi). Version 22.10.2026.
HAS NOT TRADED LIVE. FIRST THE MODE WITHOUT ORDERS (2_run_dry.bat), THEN A DEMO ACCOUNT.
...
   + SWITCHER (switcher = 1): in a quiet block of [redacted] hours ([redacted]) the model decides: normal mode / one position / pause.
...
CODE CHECKS (tests folder)
...
- parity_sw.py: the switcher's decisions matched, except for 4 warm-up blocks.
```

In the bot's list of modules the switcher is an addition to the gold grid strategy. Its models are LightGBM
boosters, which the bot's `wb8_models.py` loads with the `lightgbm` package. `parity_sw.py` checks the bot's
switcher code against the research data. No trade log of WinBot8 is committed, so this records what the code does
and how it was checked, not a trading result.
