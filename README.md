# Web apps for student startup teams

An engineering checker was validated against hand-worked calculations and by comparing its results with a second, more detailed engine on randomised inputs. I set the specifications, chose the designs, defined the checks and reviewed the results; AI coding agents wrote most of the code.

Across 14 weeks I built 12 web apps for student startup teams: 11 were delivered as live sites and one remained a demo. Separately, 11 of the 12 share a reusable core.

![stack](https://img.shields.io/badge/stack-Next.js%20%7C%20TypeScript%20%7C%20Supabase-black)
![code](https://img.shields.io/badge/code-private%2C%20owned%20by%20the%20teams-lightgrey)

> **Three projects, one per branch:**
> [Decision Rehearsal Lab](https://github.com/markkturkk-a11y/portfolio/tree/decision-rehearsal-lab) ·
> [Trading bot system](https://github.com/markkturkk-a11y/portfolio/tree/trading-bot-system) ·
> **Web apps for student startup teams** (this branch)

## At a glance

I built twelve web apps for early-stage student teams, in health, marketing, finance, education, careers,
sport, the workplace, engineering and equipment reliability. Most of them stand on one shared foundation that I reused, so each new app needed only its own
part: its questions, its calculations, its reports and its look. Whenever an app gives a score about a person's
health or a company's money, fixed and tested rules calculate it, and the AI language model inside the app only
writes text. I set the specifications (AI agents helped draft them), chose the designs and set the checks; AI coding
agents wrote most of the code, and the apps belong to the teams, so their names and code are not shown here.

```mermaid
flowchart LR
    C["One shared core<br/>accounts, forms, database,<br/>language-model client, PDF reports"] --> H["Health<br/>4 apps"]
    C --> M["Finance, workplace,<br/>careers"]
    C --> E["Education, sport,<br/>marketing"]
    C --> G["Engineering<br/>checker"]
    S["Static one-page<br/>reliability model<br/>no shared core"]
```

**Key results**

- Eleven of the twelve apps share one reusable core; the twelfth (#12) is a static one-page model without it.
  Eleven were deployed as live sites for their teams, and #9 stayed a demo ([the twelve apps](#the-twelve-apps)).
- About 2,600 automated test definitions are written for ten of the apps ([results and validation](#results-and-validation)).
- Scores come from deterministic engines and never from the language model ([why](#why-scores-never-come-from-the-language-model)).

**Try a public example:** [run the synthetic inventory-rule example](https://markklementev01.vercel.app/demos/inventory-rule/) · [view its source](https://github.com/markkturkk-a11y/inventory-rule-demo). This standalone example uses synthetic material and is distinct from the private team products.

**Start here (3 minutes):** [the twelve apps](#the-twelve-apps) · [the shared core](#the-shared-core) ·
[why scores never come from the model](#why-scores-never-come-from-the-language-model) · [who did what](#credits-and-ai)

## Contents

- [The problem](#the-problem)
- [The shared core](#the-shared-core)
- [Why scores never come from the language model](#why-scores-never-come-from-the-language-model)
- [Engineering methods](#engineering-methods)
- [The twelve apps](#the-twelve-apps)
- [Results and validation](#results-and-validation)
- [How a new app was put together](#how-a-new-app-was-put-together)
- [How the process changed](#how-the-process-changed)
- [Reproduce](#reproduce)
- [Limitations](#limitations)
- [What is not public, and why](#what-is-not-public-and-why)
- [Timeline](#timeline)
- [Credits and AI](#credits-and-ai)
- [License and how to cite](#license-and-how-to-cite)

## The problem

From August to November 2026, over 14 weeks, I built web products for early-stage student teams: 12 apps, 316
commits and about 2,600 automated test definitions. The subjects had little in common: clinical questionnaires, audio
recordings, company spreadsheets, staff surveys, engineering calculations. The products had a lot in common:
accounts, forms, a database and PDF reports.

Building each one from scratch would have taken too long, and twelve separate code bases would have meant fixing
the same bug twelve times. So the work split into two layers: a core written once, and a thin layer per app.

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

Some parts of the design, and the reasons for them:

- **Supabase with row-level security.** Row-level security lets the database itself refuse to return rows the
  signed-in user is not allowed to see, so access control does not depend on every page remembering to check.
- **One language-model client.** Every app calls the model through the same module in the core. The first app
  served as the proof that the API could be called reliably from the cloud.
- **One PDF pipeline.** Report generation lives in the core, and each app supplies only its own report templates.
- **A daily keep-alive job.** The databases ran on a free tier that pauses after a period of inactivity; the job
  kept them awake.

A shared core also spreads bugs. An audit of the health self-check (#2) found a bug in the core that made a form
submit itself; the bug sat in code that the other apps on the core shared. A second example came from the education app (#4): for a
visitor with a saved login, the home page hung when the database did not answer. Public pages now skip the login
session entirely, and on private pages the session refresh gives up after a short timeout.

## Why scores never come from the language model

Anything that scores a person's health or a company's money is computed by a deterministic engine, and the
language model writes text and never produces a score. The reasons are practical:

1. A deterministic engine returns the same score for the same answers, so a test can pin the exact value. A
   language model can answer differently on the next call, and a test cannot pin a value that moves.
2. Validated clinical questionnaires come with their own scoring rules. Following those rules in code keeps the
   result tied to the published instrument; a model's paraphrase of them does not.
3. The model can fail or time out. In the health self-check (#2), the crisis-help block still works when the
   language model fails, because nothing in it depends on the model.

In the two speech apps (#7 and #8), change is measured against the person's own baseline, and the speech-exercise
app (#8) assigns no clinical grade.

## Engineering methods

These are the checks that recur across the apps, with the app where each one mattered most.

| Method | What it means | Where |
|---|---|---|
| Deterministic scoring | the score is a function of the inputs, written in code and tested | #2, #7, #8, #10 and every other app that scores |
| Personal baseline | a reading is compared with the same person's earlier readings, not with a population | #7, #8 |
| Thresholds set by simulation | textbook alarm thresholds flagged far too many of a calm person's readings as changed, so the thresholds were calibrated on simulated data to a chosen false-alarm rate | #7 |
| Worked examples as tests | the domain model must reproduce engineering calculations that were worked out by hand | #11 |
| Two independent engines | a second, more detailed model was run on randomised inputs and had to agree with the first engine | #11 |
| Sourced figures | every figure shown on the site carries its source; figures that could not be traced were replaced or left out | #6, and every legal rule in #5 is quoted from the law in force |
| Regression lock | a safety bug, once found, gets a test that fails if it returns | #7 (a crisis-phrase filter that missed dangerous phrasings) |
| Graceful failure | safety content does not depend on the language model or on a slow database | #2, #4 |

## The twelve apps

| # | Area | What the app does | What made it hard | Tests |
|---|---|---|---|---|
| 1 | Marketing | a generator of marketing documents, exported as a PDF | the first version of the shared core, and the proof that the language-model API could be called reliably from the cloud | none |
| 2 | Health | a self-check scored on validated clinical questionnaires | scores come only from a deterministic engine; the crisis-help block still works when the language model fails; an audit found a bug in the shared core that made a form submit itself | 161 |
| 3 | Sport | a progress record for athletes | charts and a PDF report | 111 |
| 4 | Education | a self-assessment tool for a training programme | the home page hung for visitors with a saved login when the database did not answer; public pages now skip the login session, and private pages give up the session refresh after a short timeout | 131 |
| 5 | Finance | a cash forecast built from a company's own spreadsheets | spreadsheet import; every legal rule the forecast relies on is quoted from the law in force | 128 |
| 6 | Careers | a skills-matching tool | every figure on the site is shown with its source; figures that could not be traced were replaced or left out | 126 |
| 7 | Health | a wellbeing check from short audio recordings | its own audio analysis, so far tested only on synthetic signals; change is measured against the person's own baseline; thresholds set by simulation after textbook thresholds raised too many false alarms; a crisis-phrase filter that missed dangerous phrasings was fixed and locked with a test | 627 |
| 8 | Health | speech exercises scored from recordings | intelligibility is scored by a deterministic engine and compared with the person's own baseline; the app assigns no clinical grade | 254 |
| 9 | Health | a prevention programme that companies offer their staff | several design directions were rejected because a health product must not frighten the person using it; finished in demo mode and not deployed | 153 |
| 10 | Workplace | a staff survey summarised as one index | the index is computed by the app, with PDF reports | 94 |
| 11 | Engineering | a checker for engineering design calculations | a domain model checked against worked engineering calculations; a second, more detailed model agreed with the first engine on randomised inputs | 814 |
| 12 | Reliability | a failure-risk page | a survival model fitted to public run-to-failure data; a static one-page model that labels its illustrative values | none |

Eleven of the twelve were deployed as live sites for their teams: ten web apps with accounts, a database and PDF reports, and the static
one-page model (#12). App #9 was finished in demo mode and not deployed. In the two speech apps (#7 and #8) the speech
recogniser is still a stand-in.

## Results and validation

Tests are written with Vitest. The Tests column above counts test definitions (`it(` and `test(` calls) in each
app's source code; a parametrised test counts once. The ten counts add up to 2,599. Apps #1 and #12 have no test
suite.

The two largest suites are the engineering checker (#11, 814 tests) and the audio wellbeing check (#7, 627
tests). Three kinds of test from the methods table are worth naming: hand-worked engineering calculations that the
domain model must reproduce (#11), agreement between two engines on randomised inputs (#11), and a regression test
that locks the fixed crisis-phrase filter (#7).

## How a new app was put together

1. **Specification.** Every product started from a written specification: the users, the scoring rules, the data
   and the checks.
2. **Core.** The new app took accounts, forms, the database layer, the language-model client and PDF reports
   from the core.
3. **App layer.** The new work was the app's own content, its engine, its report templates and its design.
4. **Tests and review.** Ten of the apps carry their own test suites. In the second half of the period, screens
   were also checked at four screen widths before I or the team saw a link (see the next section).

This split is what made 12 apps in 14 weeks practical.

## How the process changed

From October 2026, after early products had needed too many rounds of rework, I set four rules that the AI agents
had to follow for the rest:

1. find reference designs before writing code;
2. build three or four distinct design directions as working pages, then stop until I chose one;
3. take screenshots at four screen widths before I or the team saw a link;
4. build the first screen only from a mockup I had approved.

## Reproduce

The team products are private, so their results cannot be re-run from this branch. A separate [synthetic inventory-rule example](https://markklementev01.vercel.app/demos/inventory-rule/) is runnable, with [source available](https://github.com/markkturkk-a11y/inventory-rule-demo); it is not one of the private team products. The test counts were made by counting `it(` and `test(` calls in each app's source, as described under [Results and validation](#results-and-validation).

## Limitations

- The team products' code is not public, so their test counts and descriptions cannot be independently checked from this page. The separate synthetic example does not validate those private products.
- Test counts measure test definitions, not coverage or assertions. A parametrised test counts once, which
  undercounts cases; a trivial test counts the same as a hard one.
- The audio analysis in #7 has been tested only on synthetic signals, and the speech recogniser in #7 and #8 is a
  stand-in.
- App #9 was finished in demo mode and never deployed. App #12 is a static one-page model with illustrative
  values.
- The health apps are prototypes built for the teams, not certified medical devices; their questionnaires and
  crisis-help wording follow published instruments and the teams' material. "Deployed" means the team got a live
  site.
- This page reports engineering facts. It makes no claim about how many people used the apps or what happened to
  the teams' projects.

## What is not public, and why

Each product belongs to the team it was built for, so product names, links, screenshots and code stay private.
This page is written to show the engineering without revealing any of them. Access to the private code or deployed apps is not offered here.

## Timeline

| When | What |
|---|---|
| August to November 2026 | 12 apps in 14 weeks, 316 commits, eleven deployed |
| August 2026 | first app (#1) and the first version of the shared core |
| October 2026 | four process rules (reference designs, design directions, four screen widths, agreed first screen) |
| December 2026 | this case-study page |

## Credits and AI

I directed AI coding agents (Claude Code), which wrote most of the code: 225 of the 316 commits list Claude as a
co-author. I set the specifications (the agents helped draft them), chose the designs, defined the checks and
reviewed the results. The four process rules above were mine.

How I work with AI across all three projects: [credits and AI](https://github.com/markkturkk-a11y/portfolio/blob/decision-rehearsal-lab/docs/credits-and-ai.md).

## License and how to cite

No code is published on this branch, so there is no software license here. The text of this page is © 2026 Mark
Klementev.

To cite: Klementev, M. (2026). *Web apps for student startup teams: case studies.*
https://github.com/markkturkk-a11y/portfolio/tree/startup-web-products
