# Project evidence

[Portfolio](https://markklementev01.vercel.app/projects/) / [Research overview](../README.md) / [Contribution record](credits-and-ai.md)

## Decision Rehearsal Lab

| Question | Result | Where to check |
| --- | --- | --- |
| Could a signal have used future information? | On SPY, the reversal ratio fell from 5.18 to 1.49 when I restricted the flag to information available at the time. The threshold was 2. | [Counts](../bench/results/run1/run_dr_struct/h3.csv) and [corrected calculation](../README.md#dealing-range-a-finding-i-retracted) |
| Could a scanner find the same class of mistake? | I packaged ten review patterns. They found four of seven injected errors and missed the positional join. The eighth file checks a reporting convention. | [leakcheck evaluation](../packages/leakcheck/EVAL.md) |
| What did the two instruments measure? | Feature Lab screens inputs over chronological folds. Decision Lab evaluates the outcomes of a rule after costs and estimates how much data a firmer answer would need. | [Feature Lab](../packages/feature_lab), [Decision Lab](../packages/deal_lab) and [power calculation](../packages/deal_lab/src/deal_lab/audit.py) |
| Would a café shift pay for itself? | The first 60 days gave only 26 decisions. After 343 decisions the interval still included zero. Bike rentals stand in for customers. | [Study design](../generalize/README.md) and [decision records](../generalize/results/verdicts_small_vs_full.csv) |
| Would a new product cover its listing cost? | From 1,014,945 cleaned invoice lines I followed 257 launches. The simulated estimate assumes a 30% margin and omits products with no sales. | [Results and limits](../generalize/RESULTS.md) and [launch records](../generalize/results/retail/launch_record.csv) |
| Did the market conclusions hold up? | Run 1 showed no strategy beating buy-and-hold after costs and multiple testing. A later review found bias in the second run’s reversal statistic. Evidence was strongest on the FTSE 100, marginal on the DAX and inconclusive on the Nikkei. | [Dated protocols](evidence.md), [run 1](../bench/RUN.md), [run 2](../bench/RUN2.md) and [deviations](../bench/DEVIATIONS.md) |

## MLOps & Training Pipeline

- The [market training script](../bench/run_ml.py) uses [annual splits](../bench/lib/walkforward.py). The [Feature Lab YAML](../bench/results/run1/run_feature_lab/config_run1.yaml) records the settings. The public release contains aggregate results and data hashes. Run `python3 bench/verify_key_numbers.py` from the repository root to check the stored numbers.
- The [separate Python replay](../examples/retraining) tests automatic retraining on simulated prices. At the default settings, all eight models had higher error after the refit.
- The same deliberately faulty join raised the SPY score from 0.016 to 0.100 and lowered the DAX score from 0.068 to 0.006. The DAX test also lost 1,471 scored dates. [Alignment experiment](https://markklementev01.vercel.app/projects/mlops-training-pipeline/#alignment).

## Trading bot system

| Test or component | Result and scope | Record |
| --- | --- | --- |
| Strategy sweep | 4,664 configurations under two sizing rules yielded 9,328 runs across 18 signal families and 32 markets. Positive Sharpe ratios fell from 4,763 to 3,068 after costs. | [Sweep files](https://github.com/markkturkk-a11y/portfolio/tree/trading-bot-system/research/sweep) and [engine comparisons](https://github.com/markkturkk-a11y/portfolio/tree/trading-bot-system/research/engine-defaults) |
| XGBoost audit | Across the same 25 forward windows, the filter won 29.8% of 1,358 trades against 31.7% of 3,987 unfiltered trades. | [Method and figures](https://github.com/markkturkk-a11y/portfolio/tree/trading-bot-system/research/ml-audit) |
| Data engineering | Weekly requests feed monthly Parquet files. The changelog records a drop from 22 GB to 1.4 GB for 51 months of EUR/USD data. | [Platform](https://github.com/markkturkk-a11y/portfolio/tree/trading-bot-system/platform) and [changelog](https://github.com/markkturkk-a11y/portfolio/blob/trading-bot-system/platform/CHANGELOG.md#L18) |
| Model use | MetaTrader 5 and Bybit used demo accounts. The five-timeframe ensemble stayed in research. Later gold bots used Dealing Range code for sizing. | [Model history](https://github.com/markkturkk-a11y/portfolio/tree/trading-bot-system#trading-models-and-execution) and [LightGBM limits](https://github.com/markkturkk-a11y/portfolio/blob/trading-bot-system/evidence/lightgbm-switcher.md) |
| Simulator comparison | The WinBot6 replay covered 94,675,136 ticks. The final total and counts matched. The excerpt cannot establish the sequence of individual trades. | [Parity log](https://github.com/markkturkk-a11y/portfolio/blob/trading-bot-system/evidence/tick-parity/winbot6-parity-excerpt.md) |
| Operations and safety | The demo systems included broker-based reports and an account watchdog. A fake terminal tested error handling. The July–August Decision Lab audit report was not retained. | [Reporting](https://github.com/markkturkk-a11y/portfolio/tree/trading-bot-system/infra/ops), [watchdog](https://github.com/markkturkk-a11y/portfolio/tree/trading-bot-system/infra/desk) and [terminal adapter](https://github.com/markkturkk-a11y/portfolio/tree/trading-bot-system/infra/mt5-adapter) |
| Market data | A Moscow Exchange collector compared daily counts with exchange totals to find missing records. | [Collector and offline tests](https://github.com/markkturkk-a11y/portfolio/tree/trading-bot-system/market-data/moex) |

## Student startup apps

The [current twelve apps](https://github.com/markkturkk-a11y/portfolio/tree/startup-web-products#the-twelve-apps) include Mati and have all been deployed. The [earlier test counts](https://github.com/markkturkk-a11y/portfolio/tree/startup-web-products#results-and-validation) refer to the original 14-week record. The team applications are private. The [public inventory demo](https://github.com/markkturkk-a11y/inventory-rule-demo) uses synthetic inputs and has its own tests.
