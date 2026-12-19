# When should a volatility alert trigger retraining?

The [market benchmark](../../bench) refit models each year. This later experiment uses [1,578 simulated trading sessions](../../bench/tests/fixtures/synthetic_d1.csv) to test a different policy. When a volatility alert fires, the pipeline automatically fits a second copy of each model and compares it with the original on the same future dates.

[Charts and results](https://markklementev01.vercel.app/projects/mlops-training-pipeline/#drift) / [Run settings](settings.yaml) / [Replay](replay.py) / [Sensitivity analysis](sensitivity.py)

## Run from the repository root

Use Python 3.11 in a separate environment. The commands below use the included data. No market data service or account is required.

```sh
python3.11 -m venv .venv-replay
. .venv-replay/bin/activate
python -m pip install -r examples/retraining/requirements.txt
python examples/retraining/replay.py --config examples/retraining/settings.yaml --data bench/tests/fixtures/synthetic_d1.csv
python -m examples.retraining.sensitivity
```

The replay writes the settings, monitor readings, model scores and two plots to `replay-output/`. The second command writes `windows.csv` and `alerts.csv` to a new `sensitivity-output/` directory. Keep the output folders separate for each run. To try a different threshold, change `ratio` to `3.0` in a copy of the YAML file and repeat the replay with `--config` pointing to the copy and `--out ratio-3`. On this history the higher threshold produces no alert, so the script skips retraining.

## What the model knows at each close

1. Estimate daily variance from the high and low prices. The inputs are the logs of mean variance over the past 1, 5 and 22 sessions. The target is the log of mean variance over the next five sessions.
2. Fit the original models on the first 800 sessions. The longest input window consumes 21 rows and the five-day target excludes the last five. That leaves 774 labeled examples.
3. Compare the mean variance over the latest 40 sessions with the mean over the first 800. Ten consecutive readings above twice the reference trigger a refit. The first alert arrives at session 1,129.
4. Refit on the latest 252 examples whose outcomes are known by the alert. For an alert at time `t`, the newest eligible input is from `t − 5`. Fit each scaler again on those same training rows.
5. Starting the following session, score both versions on 444 forecast dates. The five-day outcomes overlap, so the errors are correlated.

## Did retraining improve forecasts?

The default refit increased root mean squared error (RMSE) for all eight models. It changed both the age and the amount of training data. I kept the alert and evaluation dates fixed and varied the number of examples in the refit.

| Training rows | Models with lower error | Median change in RMSE |
| ---: | ---: | ---: |
| 126 | 0 of 8 | +89.99% |
| 252 | 0 of 8 | +6.40% |
| 504 | 0 of 8 | +5.98% |
| 774 | 1 of 8 | +0.76% |

With equal training sizes, only the decision tree improved. The table reports the median of `100 × (refit RMSE / original RMSE − 1)` across models. [Per-model scores](https://markklementev01.vercel.app/assets/mlops/windows.csv).

The [generator](../../bench/tests/fixtures/make_synthetic_d1.py) allows volatility to cluster while its parameters stay fixed. The same detector fired at least once in [642 of 1,000 histories](https://markklementev01.vercel.app/assets/mlops/alerts.csv). That frequency measures alerts under this simulation. It does not show that the underlying process changed. The model comparison covers one alert in one history, so it cannot establish a general retraining policy.
