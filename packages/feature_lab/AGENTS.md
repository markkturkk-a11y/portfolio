# feature_lab — rules for AI agents (Claude / Kimi)

You are helping validate trading features. There is exactly ONE sanctioned workflow.

## The experiment loop
1. State a hypothesis (what should predict future returns, and why).
2. Write the feature as ONE pure module: `META` + `compute(df) -> Series`, one feature per file in `features/`.
3. Iterate with `featurecheck fast <file> --symbol S --tf h1` (seconds, INDICATIVE only).
4. Gate with `featurecheck full <file> --symbol S --tf h1` — the authoritative PASS/WARN/FAIL.
5. Record the run folder under `runs/`.

## Data integrity — you do NOT fetch data, you verify it
`data/` is gitignored and is **provided by the user** — never fetch it yourself
(not from a bucket, not from Bybit, not from any API). A local `data.lock.json`
(created by the user, not part of the repo) pins a content hash per source
(`tf/symbol`) so the user can confirm their data is the same as the data
behind earlier results.

```bash
.venv/bin/python -m feature_lab.datahash check   # assert local data == lock (exit 1 on mismatch)
.venv/bin/python -m feature_lab.datahash show     # print current per-source hashes
.venv/bin/python -m feature_lab.datahash write    # create/regenerate the local lock (only when the user supplies new data)
```

If there is no `data.lock.json`, `check` exits 1 with "lock file not found".
Tell the user; do not create the lock yourself unless the user asks.

- **When the user adds or updates the data, run `check` first** — and always
  before gating or reporting. A mismatch means your data differs from what
  produced the earlier results: stop, ask the user for the correct data, do
  NOT proceed. Never regenerate or re-download data to "fix" a mismatch.
- The hash is over canonical OHLCV content, so it ignores parquet re-encoding /
  file splitting and datetime resolution — only real values move it.
- Only run `write` when the user has deliberately supplied new/extended data;
  never to paper over a failing `check`.

## Hard rules — never violate
- `compute` is a pure, CAUSAL function: value at row i uses only rows 0..i. No `rolling(center=True)`, no global scaler fit, no future `ffill`/`bfill`.
- Declare a `seed` (int) in `META` for ANY randomness. No unseeded sampling.
- NEVER tune thresholds / config to make a feature pass.
- fast eval is NEVER authoritative — only a full-mode PASS counts.
- A FAIL is a FAIL. Form a NEW hypothesis; do not massage the validator.

## Reporting discipline
- Every claim cites its `results.json` / run folder.
- Reproduce the number before reporting it.
- Never say a feature "works" without a full-mode PASS.
- Report WARN/FAIL honestly.

## Banned anti-patterns (seen in real code)
- Absolute price / EMA / OBV levels as features (regime memorization).
- `ffill` or scaler fit over full history (leakage).
- Unseeded sampling.
- Declaring victory on tiny samples.
- Citing numbers that do not match a run on disk.
