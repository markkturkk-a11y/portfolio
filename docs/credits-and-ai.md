# How this was made

[Back to the main page](../README.md)

## Credits

Research design, code and analysis: Mark Klementev, with an AI coding assistant (Claude Code), listed as
co-author on 78% of commits; it wrote most of the benchmark code. Mark chose the questions, the hypotheses and
the pass/fail lines, and decided what counted as a failure. The AI's checks recomputed numbers from the same
output files, so they are not independent verification. The trading strategies, including the Dealing Range
rules, were described by Mark's older brother, a trader; Mark turned them into algorithms and tested them. His
brother also helped write the research site.

## Who decided what

Each row is a decision Mark made, the date it was recorded, and the file that records it. Dates marked *private
history* come from commit times in the private research repository, which are available on request but not public
(run 2 also has an outside timestamp from GitHub Actions); the other dates are written in the files themselves.

| Date | Decision | Where it is recorded |
|---|---|---|
| 22 Jul 2026 (*private history*) | Feature Lab must be able to say FAIL, and a FAIL is never fixed by tuning the validator | [`packages/feature_lab/AGENTS.md`](../packages/feature_lab/AGENTS.md) |
| 3 Aug 2026 | Decision Lab must be able to return "no" credibly; its design was revised after a review that raised 18 objections, 17 of them accepted | [`packages/deal_lab/docs/DESIGN.md`](../packages/deal_lab/docs/DESIGN.md), [`packages/deal_lab/README.md`](../packages/deal_lab/README.md) |
| 30 Oct 2026, 23:13 UTC (*private history*) | The hypotheses, pass lines and void rule of benchmark run 1, frozen before the download | [`bench/PROTOCOL.md`](../bench/PROTOCOL.md), [order of events](evidence.md#order-of-events) |
| 31 Oct 2026, before the run | Adding a causal flag next to the look-ahead one, and scoring both | [deviation D4](../bench/DEVIATIONS.md) |
| 31 Oct 2026, after the run | Recording that the pre-registered flag was already known to look ahead | [deviation R11](../bench/DEVIATIONS.md), [`bench/RUN.md`](../bench/RUN.md) |
| 13 Nov 2026, 22:26 UTC (*private history*; also a GitHub Actions timestamp) | A second run on markets never used in development, with its own protocol frozen before its own download | [`bench/PROTOCOL_run2.md`](../bench/PROTOCOL_run2.md) |
| 14 Nov 2026 | Publishing the biased reversal statistic and rewriting the overclaiming first draft of the run 2 record, with the frozen verdicts kept | [deviation S1](../bench/DEVIATIONS.md), [`bench/RUN2.md`](../bench/RUN2.md) |
| 29 Nov 2026, 21:49 UTC (*private history*) | Running the instruments, unchanged, on two non-market datasets with thresholds fixed in advance | [`generalize/PREREG_2026-11-30.md`](../generalize/PREREG_2026-11-30.md) |

## What Mark caught or decided himself

Most catches in the [mistakes log](mistakes-log.md) were made by an AI review, an audit or a
test built to catch them, or the files do not record who made them, so they are not claimed for him here. These are the
cases the files record as his.

| Date | What Mark did | What came of it | Where it is recorded |
|---|---|---|---|
| 17 Jul 2026 (*private history*) | On the first day of the new research repository, retracted two of his own numbers: a Sharpe of 1.83 that came from an unfixed random seed, and a 3.34 that no report supported | not recorded | [`timeline.md`](timeline.md) |
| 22 Jul 2026 | Gave his own 71% model to an AI assistant as if it were someone else's work and asked for an audit | tested walk-forward, the win rate fell to 29.8% and the strategy lost money; the report also found the row-position join bug | [trading branch](https://github.com/markkturkk-a11y/portfolio/tree/trading-bot-system/research/ml-audit), [mistakes log](mistakes-log.md) row 2 |
| 31 Oct 2026, before run 1 | Added a causal displacement flag next to the pre-registered one and had both scored. The look-ahead itself was spotted in code review; who spotted it is not recorded | with the causal flag, ×5.18 became ×1.49 and he retracted the Dealing Range finding | [deviation D4](../bench/DEVIATIONS.md), [main page](../README.md#dealing-range-a-finding-i-retracted) |
| 13 Nov 2026, 22:26 UTC (*private history*; also a GitHub Actions timestamp) | Chose to repeat the benchmark on markets never used in development: the Nikkei 225, DAX and FTSE 100 | the prediction for error I1 failed there: on DAX the error destroyed a real signal instead of faking one | [`PROTOCOL_run2.md`](../bench/PROTOCOL_run2.md) ("owner decision"), [`RUN2.md`](../bench/RUN2.md) |
| 14 Nov 2026 | Published the biased reversal statistic that the AI review found, and rewrote the overclaiming first draft of the run 2 record with the AI assistant, keeping the frozen verdicts | reversal now reads as holding on FTSE, marginal on DAX and not established on the Nikkei | [deviation S1](../bench/DEVIATIONS.md), [`RUN2.md`](../bench/RUN2.md) |

## What the AI assistant did

It wrote most of the benchmark code, including the runners and their tests, part of the code and tests of the
instruments, and much of the documentation. It also ran reviews of numbers and code. Those reviews read the same
output files that produced the numbers, so they are not independent verification. One of them did catch a design
flaw: the biased reversal statistic ([S1](../bench/DEVIATIONS.md)).

The audit of Mark's 71% model was run by an AI assistant at his request, as if the model were someone else's work
([trading branch](https://github.com/markkturkk-a11y/portfolio/tree/trading-bot-system/research/ml-audit)). The
Feature Lab audit in [`packages/feature_lab/AUDIT.md`](../packages/feature_lab/AUDIT.md) was run by a smaller
Claude model with the leakage checklist, and its findings were checked by running short demonstrations.

The ten patterns of leakcheck come from a Claude Code skill in the private repository, committed on 19 October 2026
with the AI assistant as co-author. Mark packaged them as a tool and evaluated them on the benchmark's injected
bugs, with the AI assistant ([`EVAL.md`](../packages/leakcheck/EVAL.md)).

Two rule files limited what the coding agents could do. In
[`packages/feature_lab/AGENTS.md`](../packages/feature_lab/AGENTS.md):

> NEVER tune thresholds / config to make a feature pass.
>
> A FAIL is a FAIL. Form a NEW hypothesis; do not massage the validator.

And in [`packages/deal_lab/AGENTS.md`](../packages/deal_lab/AGENTS.md): "Never tune to pass." Feature Lab's test
suite includes one check (`tests/test_agent_docs.py`) that its rule file exists and mentions the key rules; it
tests documentation, not the instrument, so the instrument itself has 71 tests.

## About this public repository

This repository was assembled in December 2026 from a private research repository. That repository holds 514
commits on 18 branches between 17 July and 1 December 2026, and the AI assistant is listed as co-author on 78% of
them. It keeps the original commit times that the pre-registration claims rest on. It also holds trading-bot code
and broker data, which is why it stays private. Commit hashes and timestamps of that history are available on
request. The changes made while copying files here are listed in
[`evidence.md`](evidence.md#changes-made-for-publication).

## Related projects

For the [trading system](https://github.com/markkturkk-a11y/portfolio/tree/trading-bot-system), Mark specified the research questions, tests and pass criteria. His brother supplied the trading rules. A coding assistant wrote much of the implementation, tests and documentation.

For the [student apps](https://github.com/markkturkk-a11y/portfolio/tree/startup-web-products), Mark set the specifications, chose the designs, defined the checks and reviewed the results. Coding agents helped draft specifications and wrote most of the code. In the August–November engineering record, 225 of 316 commits list Claude as a co-author. These counts refer to the original set of projects, which included the sports tracker.

## Terms in the records

The run records and some code comments use words from the AI sessions:

- "Orchestrator" or "orchestrating model": the main Claude Code session that Mark directed. "Subagents" or
  "haiku agents" are smaller AI sessions it started for checks.
- "Fable": the Claude model that reviewed the run 2 record in a separate session. `bench/DEVIATIONS.md` calls
  this an independent AI review; it was independent of the session that wrote the record, but it is still an AI
  check, not verification by a person or by a second implementation.
- "Task text": Mark's instructions to an AI agent.
- "Journal", "PLAN" and "CHALLENGE2": private planning notes. They are not published.
