# Decision Lab (package `deal_lab`)

Decision Lab judges a decision rule by its recorded outcomes after costs and answers yes, no, or "not enough data
yet", with an estimate of how many decisions in total a firm answer would need. The package keeps its original
name, `deal_lab` (a deal is one decision with a recorded outcome), because the frozen benchmark files refer to it.
Version 1.0 on 20 August 2026; version 1.1 (dated 18 October 2026 in its changelog, first committed on 31 October)
after an audit, and the tests written for its fixes, found four leaks; 101 tests.

[Back to the main page](../../README.md)

An instrument for deciding whether a trading edge is **real**.

It is built to be able to return "no" credibly. That sounds modest and is the
entire point: a pipeline that can only report discoveries is not a measurement
device. Every safeguard here closes a specific way the answer could be faked.

## Install

```bash
# from a checkout of this repo (run from the repo root), editable
pip install -e packages/deal_lab
# editable with the extras
pip install -e "packages/deal_lab[boost,parquet,dev]"
```

Runtime needs only `numpy`, `pandas`, `scipy` (Python 3.10+). Extras:
`boost` (CatBoost/XGBoost robustness arm), `parquet` (pyarrow), `plots`, `dev`.
Version 1.1 changes some results relative to 1.0 -- see
[`CHANGELOG.md`](CHANGELOG.md) before comparing numbers.

## Try it

```bash
python packages/deal_lab/examples/quickstart.py
```

About 20 seconds. It runs the whole pipeline twice on four independent synthetic markets (seeds 0 to 3): once
with no edge, where the verdict is FAIL, and once with a planted edge, where the k=1.0, H=8 cell passes on all four
markets and the verdict is PASS. With a single market both runs would end UNDERPOWERED, because a PASS needs three
independent directions.

## Use

```python
from deal_lab import Dataset, Study

# bring your own OHLCV: any source, any market, any entry timeframe
ds = [Dataset(entry=h1_df, path=m10_df, symbol="SBER", tz="Europe/Moscow")]

st = Study(ds, workdir="runs")
st.carve_holdout(months=12)      # FIRST, before anything is measured
st.correlation_structure()       # how many INDEPENDENT instruments, really
st.calibrate()                   # GATE: reads zero on nothing, finds a planted effect
cells = st.phase0()              # the measurement (refuses without the gate)
st.verdict(cells)
```

Each step refuses to run out of order: `calibrate()` needs the carve,
`phase0()` needs the calibration, `verdict()` measures the correlation
structure itself if you skipped it, and the hold-out opens once.

Or from the shell:

```bash
deal-lab calendar  --entry h1.csv --path m10.csv --symbol SBER --tz UTC
deal-lab run       --entry h1.csv --path m10.csv --symbol SBER --tz UTC --out runs
deal-lab audit     --trades my_trades.csv --pnl-col pnl
```

### Data contract

Two frames per instrument, columns `ts, open, high, low, close[, volume]`:

* **entry** — the timeframe decisions are taken on (m15, h1, h4, d1 ...)
* **path** — a *finer* timeframe, used only to resolve which barrier was
  touched first (typically m1–m15)

The time contract is strict, because each silent assumption about time is a
way to leak the future:

| Rule | Why |
|---|---|
| `ts` is the bar **open**; pass `stamp="close"` (or `("open", "close")`) otherwise | an entry frame stamped at open with a path stamped at close hands every label one path bar of the future |
| `ts` carries a timezone; naive times need `tz=` | MT5 exports server time, not UTC; hour and weekday features would shift silently |
| the entry bar length is measured (or `entry_bar_seconds`) | 1.0 assumed one hour and filled h4 entries three hours before the bar closed |
| NaN prices are dropped with a warning | they would poison the running max/min of every later label |

On construction the dataset checks that the path bars inside each entry bar
reproduce its high and low (`Dataset.alignment()`), and warns when a one-bar
shift fits better. Gaps are expected and must stay gaps. Horizons resolve
through the **bar index**, never by minute arithmetic, which is what makes the
same code correct on 24/5 FX, on an exchange session calendar and on 24/7
crypto.

## What each device defends against

| Device | The specific lie it prevents |
|---|---|
| Symmetric barriers, resolved-only target | geometry explaining the label instead of market state |
| `dLL` = reduced vs full, identical intercept | crediting ordinary recalibration to predictive features |
| Fill at the next path-bar open | a directional half-bar execution leak |
| Purge + embargo | training labels reaching into the test window |
| Average-uniqueness weights | overlapping labels posing as independent |
| Block bootstrap, widest block gates | overconfident intervals against a 1–3 pp effect |
| Per-cell empirical null, on sign-flipped copies of the data itself | a nominal p-value that misfires (measured at 17% FPR in development, not 5%) |
| Power curve, scored with the full pass rule | mistaking a blind instrument for absence of effect |
| BH within pre-registered families, per symbol | twenty cells per symbol producing one "discovery" by chance |
| Controls handed to **both** models | drift and selection posing as skill |
| One hold-out boundary for all symbols, carved first; the research slice is hash-checked and every opening is written to the lock | a second look at the confirmation data, or a look through a correlated symbol (the lock guards against accidents, not against deleting it on purpose) |
| Gap-aware stops and a declared `CostModel` | an EV that assumes every stop fills at its level |

## The two calibrations, and why both

**Reads zero on nothing.** Run the pipeline on a market with no conditional
signal. A positive `dLL` there means the machinery manufactures edge. For a
directional target that market is built from your own research data: every
entry bar, with its path bars, is mirrored on the toss of a coin. Calendar,
gaps, volatility clustering and bar shapes stay real; only the direction of
the next bar becomes unpredictable. (`calibrate(synthetic=True)` gives the
1.0 synthetic 24h market; `per_symbol=True` calibrates every symbol on its
own data.)

**Finds an effect that is there.** Inject a known effect of increasing size and
see where detection starts. An instrument that always reads zero passes the
first test perfectly and is useless.

Skipping the second is the common mistake. Without it a FAIL cannot be
distinguished from a blind instrument — and in development the power threshold
moved by **4×** simply by changing market and history length.

Both are target- and market-specific. Numbers measured for a directional target
on FX say nothing about an amplitude target on equities.

## Counting replications honestly

Twenty correlated instruments are not twenty replications. `correlation_structure()`
returns the participation ratio of the return-correlation eigenvalues; on a
twenty-name single-market panel in development it measured **5.0 effective directions**, so a
verdict rule counting tickers would overstate the evidence fourfold.

## What was learned running it

The development write-ups are not included in this copy, because they were run on broker data. The short version
(numbers measured on that data; they cannot be reproduced from this repository):

* Across 30 pre-registered experiments on FX and metals, no directional edge
  survived. Apparent wide-barrier effects decomposed into **51% collider
  selection + 28% base-rate drift**, residual not significant.
* An amplitude effect *did* replicate strongly — and then turned out to be
  **intraday/weekly seasonality**, which is real, well known, and directionally
  neutral. Withdrawn as a finding.
* A negative `dLL` does **not** prove absence: with a small true effect the
  full model loses to the baseline because variance dominates. Measured, not
  assumed.
* Auditing 115 archived runs, the best Sharpe (+1.96) **did not clear** the
  selection threshold expected from the 72 distinct trials among them (+2.88).
  Multiplicity, not ideas, was the binding constraint.

## Documentation map

| Doc | For whom |
|---|---|
| [`AGENTS.md`](AGENTS.md) | agents driving the package — rules with teeth and known traps |
| [`docs/DESIGN.md`](docs/DESIGN.md) | the full specification this implements |
| [`docs/TEST_COVERAGE.md`](docs/TEST_COVERAGE.md) | spec-test matrix, 19/19, and what is NOT covered |
| [`CHANGELOG.md`](CHANGELOG.md) | what changed between versions and which numbers it moves |

## Layout

```
src/deal_lab/
  data.py        bring-your-own OHLCV, time contract, alignment check, locked hold-out
  labeller.py    first-touch tables via searchsorted on monotone cummax/cummin, any timeframe
  features.py    seven baseline features + a causality prover
  power.py       sign-flip and synthetic markets, per-cell null, power curve, deflated Sharpe
  models.py      offset logistic (L-BFGS) + optional boosting robustness arm
  validation.py  walk-forward, uniqueness weights, block bootstrap, BH-FDR
  phase0.py      the dLL measurement, one code path for synthetic and real
  ev.py          EV gate: decile-conditioned tables, CostModel, gap-aware stops
  audit.py       audit a realised trade record
  study.py       the driver that keeps the steps in the only valid order
docs/
  DESIGN.md          the full specification this implements
```

## License

MIT.
