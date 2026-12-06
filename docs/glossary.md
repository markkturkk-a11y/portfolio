# Glossary

[Back to the main page](../README.md)

**Rank IC (information coefficient).** The rank correlation between a forecast made at the close of a day and
what happened afterwards. 0 means no information; on daily index data, real effects on the direction of returns
are usually below 0.1.

**Look-ahead, or leakage.** Any use of information that was not available at the moment of the decision, such
as a bar that had not closed yet. It makes a weak idea look strong in a backtest and fail in real use.

**Truncation proof.** Feature Lab's leakage check: recompute a feature on data cut at a sampled date and confirm
that its past values do not change. A feature that changes was using later data. Because the dates are sampled, a
leak that touches only a few rows can slip through.

**Pre-registration.** Writing down the hypotheses, the data, the tests and the pass lines, and committing them,
before downloading the data. It stops the analyst from choosing the test after seeing the result.

**Positive control.** An effect known to exist, measured by the same pipeline. Here it is the predictability of
market volatility. If the pipeline cannot find it, its "no" answers mean nothing and the run is void.

**Walk-forward testing.** Fit on data up to a date, test on the period after it, move forward, repeat. The model
never sees the period it is judged on.

**Embargo.** A gap left between training and test periods, so that a label spanning several days cannot leak
across the boundary. Feature Lab fits no model, so it trims the embargo at the edges of each fold instead.

**Permutation test.** Shuffle the link between inputs and outcomes many times and see how often chance alone
does as well as the real result. Block permutation shuffles whole blocks of days to keep their serial structure.

**Benjamini-Hochberg (false discovery rate).** A correction for testing many ideas at once. It limits the expected
share of false discoveries among everything that passes.

**Deflated Sharpe ratio.** The probability that a strategy's Sharpe ratio is real after accounting for how many
variants were tried and for non-normal returns. A naive test treats the best of 48 variants as if it were the
only one.

**Statistical power and minimum detectable effect.** Power is the chance that a test finds an effect of a given
size. The minimum detectable effect is the smallest effect the test finds in 80% of runs. A "fail" says little
about effects smaller than that.

**Block bootstrap.** Resampling blocks of consecutive outcomes to get an interval for the mean when outcomes are
correlated in time. Decision Lab uses three block lengths and trusts the widest interval.

**Effective number of directions.** How many independent sources of evidence a set of results really contains.
Ten copies of one market count as about one. Decision Lab needs at least three before it can say yes.

**Triple-barrier label.** The outcome of a trade defined by which comes first: the profit target, the stop or the
time limit.

**Buy-and-hold.** Owning the index the whole time. Any active strategy has to beat it after costs to be worth
running.

**Sharpe ratio.** Average return divided by the variability of returns, usually annualised. Higher means more
return per unit of risk. Picking the best of many Sharpe ratios inflates it, which is why the deflated version
exists.

**Hold-out.** A final slice of data set aside before any analysis and used once, for the last check. Decision Lab
carves it first, checks a hash of the research data on every use and writes every opening of the hold-out to a
lock file.

**Correlation ratio (η).** Feature Lab's score for a categorical feature: how much of the outcome's variance the
categories explain. It is never negative, so it carries no direction.

**dLL.** Decision Lab's measure of predictive value: how much the log-loss improves when the candidate features are
added to a baseline model with the same intercept. Positive means the features help.

**HAR model.** A standard volatility forecast that averages recent daily, weekly and monthly volatility. The
benchmark uses it as the positive control.

**Diebold-Mariano test.** A test of whether one forecast's errors are smaller than another's on the same data.
Newey-West errors correct it for overlapping, correlated forecast errors.

**Stationary bootstrap.** A block bootstrap whose block lengths are random, used for intervals on time series.
