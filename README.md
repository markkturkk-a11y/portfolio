# Web apps for student startup teams

I worked with student teams on twelve web apps. I set the product requirements, chose the designs and checked the results against worked examples and test cases. The teams own their apps and data.

In the cash-flow app, a company could have enough money at the end of the month and still miss a payment on Friday. The most useful check was to compare the projected balance with a spreadsheet, day by day, after allowing for late receipts.

[Case study](https://markklementev01.vercel.app/projects/student-team-apps/) / [Try the inventory rule](https://markklementev01.vercel.app/demos/inventory-rule/) / [Demo source and tests](https://github.com/markkturkk-a11y/inventory-rule-demo) / [Research](https://github.com/markkturkk-a11y/portfolio) / [Trading](https://github.com/markkturkk-a11y/portfolio/tree/trading-bot-system)

## The twelve apps

All twelve apps in the December 2026 portfolio have been deployed. A deployment means the team received a working site. The list includes Mati in place of the earlier sports tracker. The [original test counts](#results-and-validation) cover the earlier set.

| App | How it works |
| --- | --- |
| Marketing document builder | Turns a team’s answers into a PDF report. |
| Health self-check | Applies questionnaire scoring rules and keeps help information available if the text service fails. |
| Mati | Guides children through practical arithmetic, such as calculating change or scaling a recipe, with hints at each step. |
| Training self-assessment | Lets learners assess their progress in a training program. |
| [Cash-flow forecast](https://markklementev01.vercel.app/projects/student-team-apps/#cash-flow) | Calculates each counterparty’s median payment delay from planned and actual receipt dates. It shifts projected receipts and reports the date, depth and duration of a cash shortfall. |
| Career-change planner | Matches existing skills to possible career paths and cites the source of each figure. |
| Voice-based wellbeing prototype | Compares audio features with a personal baseline. Signal tests used simulated audio. |
| [Speech practice](https://markklementev01.vercel.app/projects/student-team-apps/#speech) | Aligns expected sounds with a transcript and compares syllable accuracy with the median of the first three sessions. The prototype uses a stand-in recognizer. |
| Workplace wellness tracker | Shows employees their own trends and employers a department summary. |
| Employee engagement survey | Converts responses to an index and a PDF report. |
| Relay protection settings checker | Calculates relay settings and flags cases where the wrong protective device could trip first. |
| [Equipment failure risk](https://markklementev01.vercel.app/projects/student-team-apps/#equipment) | Fits a Weibull survival curve to 100 simulated engine lifetimes in NASA’s C-MAPSS FD001 training set. |

The equipment model asks a conditional question. Given that an engine has lasted `t` cycles, what is the chance it fails within 30 more? The model computes `1 − S(t + 30) / S(t)`, where `S` is the fitted survival probability. The estimate rises from 17.5% at cycle 150 to 46.8% at cycle 200. This is a fleet estimate based on age alone. [Python calculation and plot](https://markklementev01.vercel.app/assets/equipment_life.py).

## The problem

An engineering calculator and a speech exercise need different tests, but both need accounts, forms and reports. I used a shared core so a fix to login handling or PDF generation could reach the other apps. The same choice also let a fault in one form spread across projects.

## The shared core

Eleven of the twelve apps run on one reusable core. It holds accounts, forms, the database layer, the client that
calls the language model, and PDF reports. Each app adds its own content, report templates and design, plus the
engine its subject needs: questionnaires and scoring, behavioural metrics, spreadsheet import, audio analysis or
engineering checks. The twelfth, a static one-page model, does not use the core.

```mermaid
flowchart TB
    U["Browser"] --> P["Next.js pages<br/>public pages skip the login session;<br/>private pages give up a stalled session refresh"]
    P --> L["App layer<br/>content, design, report templates"]
    L --> EN["Deterministic engine<br/>questionnaires, metrics, spreadsheet import,<br/>audio analysis, engineering checks"]
    L --> CORE["Shared core<br/>accounts, forms, database layer,<br/>language-model client, PDF reports"]
    EN -->|"score"| R["Report page and PDF"]
    CORE -->|"text only"| R
    CORE --> DB[("Supabase<br/>PostgreSQL, authentication,<br/>row-level security")]
    CORE --> LLM["Language-model API"]
    K["Daily keep-alive job"] -.-> DB
```

The stack is Next.js, TypeScript, Tailwind CSS, Supabase (PostgreSQL, authentication and row-level security), a
language-model API, PDF reports, Vitest for tests and Vercel for hosting.

The applications used these components in different ways.

- **Supabase with row-level security.** Row-level security lets the database itself refuse to return rows the
  signed-in user is not allowed to see, so access control does not depend on every page remembering to check.
- **One language-model client.** Apps that need generated text call a common module. The scoring engine runs separately.
- **One PDF pipeline.** Report generation lives in the core, and each app supplies only its own report templates.
- **A daily keep-alive job.** The databases ran on a free tier that pauses after a period of inactivity; the job
  kept them awake.

A form in the health self-check could submit itself because of a bug in the shared code. In the training app, a saved login could leave the homepage waiting for an unavailable database. Public pages now skip the session check. Private pages stop waiting after a timeout.

## Why scores never come from the language model

A questionnaire has a published scoring rule. I can check the result against a worked example and repeat that test after a change. The language model explains the result separately. If the explanation times out, the score and the health self-check’s help information remain available.

The [inventory demo](https://markklementev01.vercel.app/demos/inventory-rule/) illustrates the same separation with synthetic data. Switch off the explanation and change the stock level. The order decision still updates. This is a standalone example, separate from the team products.

## Engineering methods

The following checks and app numbers refer to the August–November engineering record.

| Method | What it means | Where |
|---|---|---|
| Deterministic scoring | fixed inputs give a testable score | #2, #7, #8, #10 and every other app that scores |
| Personal baseline | each reading is compared with that person’s earlier readings | #7, #8 |
| Thresholds set by simulation | textbook alarm thresholds flagged far too many of a calm person's readings as changed, so the thresholds were calibrated on simulated data to a chosen false-alarm rate | #7 |
| Worked examples as tests | the domain model must reproduce engineering calculations that were worked out by hand | #11 |
| Two independent engines | a second, more detailed model was run on randomised inputs and had to agree with the first engine | #11 |
| Sourced figures | figures were traced to their sources or removed | #6 and the rules used in #5 |
| Regression lock | a safety bug, once found, gets a test that fails if it returns | #7 (a crisis-phrase filter that missed dangerous phrasings) |
| Graceful failure | safety content does not depend on the language model or on a slow database | #2, #4 |

## Results and validation

The original 14-week record covered 316 commits. Eleven projects had gone live and the workplace wellness app was still a demo. It has since been deployed. The table keeps the sports tracker at #3 so its 111 tests stay with the right product.

I counted `it(` and `test(` calls in the Vitest suites. The ten suites contained 2,599 test definitions. A parameterized test counts once even if it runs on many inputs. These counts describe the earlier code, give no measure of coverage and exclude Mati.

<details>
<summary>Test counts by app, August–November 2026</summary>

| # | App in the original set | Test definitions |
| ---: | --- | ---: |
| 1 | Marketing document builder | No suite |
| 2 | Health self-check | 161 |
| 3 | Sports tracker | 111 |
| 4 | Training self-assessment | 131 |
| 5 | Cash-flow forecast | 128 |
| 6 | Career-change planner | 126 |
| 7 | Voice-based wellbeing prototype | 627 |
| 8 | Speech practice | 254 |
| 9 | Workplace wellness tracker | 153 |
| 10 | Employee engagement survey | 94 |
| 11 | Relay protection settings checker | 814 |
| 12 | Equipment failure risk | No suite |

</details>

For relay protection, I checked the calculation against worked examples and compared two engines on randomized inputs. The voice prototype had a different failure. Its phrase filter missed some crisis wording. A regression test now covers those cases.

## How a new app was put together

I specified who would use the app, which inputs it needed and what result would count as correct. The project then added its own calculations, content and report templates to the shared core. The static reliability page runs separately in the browser.

## How the process changed

From October 2026, I reviewed reference designs and chose among three or four working layouts before approving the first screen. The review included screenshots at four widths before the team received a link.

## Reproduce

The [public example](https://github.com/markkturkk-a11y/inventory-rule-demo) includes the complete inventory rule, browser interface and Node.js tests. Its tests exercise the order threshold and a failed explanation. It cannot verify results from the private apps.

## Limitations

The speech recognizers in the two prototypes are stand-ins. The health projects have no clinical validation. The deployment count records delivery to teams. It provides no information about usage, grants awarded to individual teams or subsequent outcomes.

## What is not public, and why

The teams retain their code, user data and deployment links. The descriptions here cover the engineering decisions I can discuss publicly. The test counts come from the original project files and cannot be independently recounted from this branch.

## Timeline

| Date | Milestone |
| --- | --- |
| August 2026 | First app and initial shared core |
| October 2026 | Design review and four-width screen checks |
| November 2026 | End of the 14-week engineering record |
| December 2026 | Updated portfolio of twelve deployed apps including Mati |

<a id="credits-and-ai"></a>

## Contributions

I set the specifications, selected designs, defined the acceptance checks and reviewed the results. See the [contribution record](https://github.com/markkturkk-a11y/portfolio/blob/decision-rehearsal-lab/docs/credits-and-ai.md#related-projects) for the division of implementation work.

## License and how to cite

No code is published on this branch, so there is no software license here. The text of this page is © 2026 Mark
Klementev.

To cite: Klementev, M. (2026). *Web apps for student startup teams: case studies.*
https://github.com/markkturkk-a11y/portfolio/tree/startup-web-products
