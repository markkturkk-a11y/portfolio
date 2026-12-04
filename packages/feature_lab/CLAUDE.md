@AGENTS.md

## Claude Code notes
- Use the brainstorming skill before designing a new feature family.
- The `featurecheck` CLI is the only sanctioned way to evaluate a feature; do not hand-roll IC/backtests.
- Data lives under `data/` (gitignored) and is provided by the user — never fetch it. When it is added/changed and the user has a local `data.lock.json`, assert integrity with `python -m feature_lab.datahash check` before running the pipeline.
