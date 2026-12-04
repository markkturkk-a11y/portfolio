# run2 verdicts (frozen rules, PROTOCOL_run2.md section 4)

| id | prediction | verdict |
|---|---|---|
| R2-H6 | volatility positive control | CONFIRMED |
| R2-H3 | causal displacement doubles the true-flip rate (run1 predicts: no) | NOT CONFIRMED |
| R2-H10 | short-term reversal (M1b, h = 5) | CONFIRMED |
| R2-H7 | known bugs fake results (I1-I3, I5-I7) | NOT CONFIRMED |

## R2-H6

| asset | HAR IC h5 | HAR IC h20 | ridge diff h5 | ridge diff h20 | pass |
|---|---|---|---|---|---|
| N225 | 0.451 | 0.336 | +0.0008 | +0.0034 | True |
| GDAXI | 0.525 | 0.389 | -0.0002 | +0.0000 | True |
| FTSE | 0.464 | 0.361 | -0.0001 | -0.0001 | True |

## R2-H3 (flag b, causal; flag a ratio for reference only)

| asset | with: true / n | without: true / n | ratio | p one-sided | flag a ratio |
|---|---|---|---|---|---|
| N225 | 31 / 126 | 25 / 150 | 1.48 | 0.0512 | 6.71 |
| GDAXI | 17 / 93 | 33 / 193 | 1.07 | 0.4027 | 6.41 |
| FTSE | 29 / 124 | 28 / 169 | 1.41 | 0.0726 | 29.91 |

## R2-H10 (M1b, return, h = 5)

| asset | IC (mean of years) | p | BH | pooled IC [95% CI] |
|---|---|---|---|---|
| N225 | 0.0614 | 3.8e-05 | True | 0.0340 [-0.0005, 0.0696] |
| GDAXI | 0.0620 | 0.00082 | True | 0.0466 [0.0061, 0.0873] |
| FTSE | 0.0837 | 7.2e-05 | True | 0.0680 [0.0333, 0.1039] |

## R2-H7

| bug | holds |
|---|---|
| I1 | NOT CONFIRMED |
| I2 | CONFIRMED |
| I3 | CONFIRMED |
| I5 | CONFIRMED |
| I6 | CONFIRMED |
| I7 | CONFIRMED |
| I4 | not judged |

I7 (naive PSR of the variant chosen by test Sharpe, N = 1):

| asset | chosen variant | reported Sharpe | naive PSR | DSR |
|---|---|---|---|---|
| N225 | sign:M3:h5:LS | 0.408 | 0.9860 | 0.3485 |
| GDAXI | return:M2:h5:LF | 0.605 | 0.9988 | 0.0311 |
| FTSE | return:M3:h5:LF | 0.450 | 0.9956 | 0.0900 |

Secondary (H4, H5 as computed by run_ml, no new rule): see verdicts.json.
