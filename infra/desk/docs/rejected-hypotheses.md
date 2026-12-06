Translated from the Russian original in the private research repository (December 2026). Numbers and verdicts are
unchanged apart from the volatility AUC of 0.92, which came from a leaky label: notes dated December 2026 mark it
where it is quoted. The trading bots' parameters and the name of a third-party Telegram channel were removed.

The DEX (pump.fun) entries below are data analysis and paper trading. The DEX bots recorded simulated buys and
sells at observed prices and had no code that placed orders. A "bank" in those entries is a simulated balance (the duck bot started
each one at $500). One entry used to say "the competition"; it meant v2 and v3 of the duck bot running side by side
on the same signals, each with its own simulated bank, and now reads "the side-by-side paper test".

"live" in the tables below means a bot running on the Bybit demo account, not real money. Phrases such as "we
collect it" or "we make money" are the expectations written at the time, not results; no strategy here was
shown to make money after costs.

# What was tested, and the outcome

A register of tested hypotheses. Read it FIRST before any new idea, so that
nothing already dead gets run again.

Test methodology: walk-forward (train/test split by time), the Deflated
Sharpe Ratio against curve-fitting, a money hurdle (real costs: taker
0.055%, maker 0.020%, round-trip ~11bp). "0.50" = direction accuracy at
coin-flip level. AUC 0.50 = no edge.

---

## Laws (meta-conclusions; everything follows from them)

1. **Direction from price/volume/indicators is dead.** Proven in 8+
   independent ways (see the table). Accuracy ~0.50 everywhere.
2. **Volatility is predictable, direction is not (~0.50).** You can know WHEN
   it will shake; you cannot know WHICH WAY. *Note added December 2026: the AUC
   of ~0.92 once quoted here came from a label that leaked future data; after
   the fix the correlation was 0.38 to 0.68.*
3. **Only "forced flow" gives an edge**: the funding clamp, options expiry,
   positioning skew. Everything else is noise.
4. **Stops redistribute money but do not create an edge.** Liquidity, levels
   and stop sweeps give no directional advantage.
5. **Statistically significant ≠ economically significant.** A signal can be
   real and still be smaller than the fees; then it is useless.
6. **Curve-fitting is caught by walk-forward + DSR.** In-sample "green
   cells" (best hold-time, best z-threshold) are almost always overfitting.

---

## Rejected

| Hypothesis | Result | Verdict |
|---|---|---|
| RSI overbought → short / oversold → long | 0.50 | dead |
| MACD → direction | 0.50 | dead |
| Bollinger / DI / ADX range → direction | 0.50 | dead |
| Volume: large buys=rise, sells=fall (5m and 1h) | 0.50 | dead |
| Momentum / mean-reversion of the next bar | 0.50 | dead |
| The next 5–10 candles after the signal (not only 1) | 0.50 | dead |
| Triangle breakout + retest (hold 5/8/10/15/20…60 min) | 0.50 | dead |
| Entry at a level without confirmation + tight stop | no edge | dead |
| Liquidity breakout / support-resistance levels | no edge | dead |
| ORB (opening range breakout) on stocks / gold | no edge | dead |
| London gold fix | no edge | dead |
| ICT concepts (order blocks, FVG, etc.) | no testable edge | dead |
| Optiver-2023 beta residual (carried over from the article) | 0.508 | dead |
| Kimchi premium / cross-exchange spread | no executable edge | dead |
| IV–RV / VRP on spot instruments | no edge (this is an options topic) | dead |
| Basis / cash-and-carry at our size | no edge | dead |
| N-Beats / TFT / DeepLOB / RL for direction | no data/edge for production | out of our reach |
| **Straddle at the moment of vol: contrarian (limit orders, catching the pullback)** | −19.8bp/trade, −707% of capital (you sell vol into vol) | dead |
| **Straddle at the moment of vol: breakout (stops, with the move)** | gross +12.5bp, but costs ~13.5bp → −0.5bp/trade ≈ zero. Even with a vol oracle | practically dead |
| storm improvements: +HAR (daily vol), +time of day, their combination | +0.01–0.02 corr across 6 sweep variants = multiple-testing noise; tier accuracy does not rise | do not deploy; the baseline is at the feature ceiling |
| Quantile regression q85 for storm | tier-3 capture 19→42%, but tier accuracy 86→73%: a trade-off, not an upgrade | kept in reserve: switch it on if the live scorecard shows tier-3 under-capture |
| EMA9 side on a storm signal (direction) | side guessed right 46% of the time (anti-prediction); best variant +2.4bp < the +4bp criterion, t≈0.5 | dead |
| Small take-profit during a storm ("promised 0.8, took 0.6") | strictly worse than holding, by 5-6bp: it amputates the fat tails (win 40-47%), law #5 | dead |
| BOTTOM LINE on direction during a storm: the information exists (+12.5bp gross for the breakout), but it lives where entry is expensive (taker 13.5bp); where entry is cheap, there is no information | the market prices information at its cost (a 1bp gap over 3572 signals) | the machine does not get it; a human decides the side |
| Contrarian RSI + hold30 during a storm (winner of an honest sweep of 20 rules x 5 exits) | the +60bp on the first final holdout turned out to be a two-week regime: on the extended sample (613 trades, new final holdout 246) the mean is −13.3bp | dead; the sweep with selection and a final holdout worked as it should |
| Meta-filter "should we enter" (meta-labeling, logistic regression on 367 past trades, 11 context features) | AUC 0.468 on new trades, worse than a coin flip; the filtered baskets are worse than the unfiltered ones | meta-labeling amplifies an existing edge; there is no edge, so there is nothing to amplify. Revisit only on the live scorecard dataset (n>2000) |
| Trailing stop with activation after 0.6x of the promised move | −4.2bp: before activation the stop bleeds, after activation it chokes the tails | dead; a pure trailing stop (+18.7) lost to a simple hold30 (+22.6) |
| Exotic timeframes 2/4/6/8/13 min ("nobody looks there") | sign continuation 44-49% on all of them; the only structure is a micro-reversal on the ordinary 5m (bid-ask bounce), already tested as -lastbar: −13.5bp net | slicing candles differently does not create information |
| Directional memory during a storm at horizons of 15m-4h | corr(before,after) ~+0.1 at all horizons, but the sign is ~50%: the memory sits only in rare tails; it is the same breakout +12.5bp gross that costs eat up | CHAPTER CLOSED: direction from price during a storm (on any timeframe and horizon) is priced by the market at the cost of execution |
| A battery of mechanisms during a storm: aggressor flow (Binance taker), BTC lead-lag, OI dynamics, perp basis, Bollinger 20/2 | all dead; the "winner", basis fade (+54bp on the final holdout), died on 145 days/683 trades: +8.2bp t=0.82, without memecoins −3.2, halves −9.5/+25.8 | direction during a storm is closed for non-price data too; a ghost pattern: the AKE regime of the last 2 weeks posed as an edge three times |
| COT contrarian on metals (funds at an extreme -> trade against them), 2006-2026, LBMA fixes | gold: −31.4% over 20 years (win 73%, but rare routs: gold speculators are trend followers and stay right for years); silver +33.8% at t=0.46 = zero | dead. IMPORTANT: read a fund extreme in gold (/cot) as "the trend is alive", NOT as a short signal |
| ML "BTC direction from OI" (6 years of daily + a year of hourly data, 9 features, walk-forward) | sign 50.0%/50.7% OOS, worse than the "price-only" control; OI carries no directional information | dead; RL on top is cancelled automatically (nothing to amplify) |
| Pairs/cointegration in crypto (selection by half-life of 1-7d on train, entry at z>2) | −347bp/trade on the final holdout (t=−1.4): win 61%, but cointegration breaks (HYPE went off into its own trend: −1100bp) eat everything | dead; coin "connectedness" depends on the regime and is not structural; shorting the spread against a runaway coin is fatal |
| MOEX: closing of dividend/idiosyncratic gaps (down-gap ≤−3.5% with a calm index, 10 blue chips, 2018-2026) | 56 events: excess return +0.2..0.5% at t=0.1-0.7, which is noise; "gaps close" no faster than market drift | dead |
| Flash rebound on alts (ΔOI3h≤−4% + 1.5σ, buy-the-dip/fade, a year of hourly data, 13 coins) | buy-the-dip: t=0.47, median −47bp; squeeze fade: −78bp t=−1.05. Alt cascades do not produce a hepta-type rebound (thin order books, a mess) | dead. Post-hoc observation "ride ON the squeeze" (+66bp in both halves): do NOT trade it; recheck when a 2nd year of OI has accumulated |
| futoi contrarian against individuals in MOEX single-stock futures (6 years of weekly data, z>1.5) | portfolio −9.4%/year t=−0.94, 31 trades; SBER/VTBR in profit, but TATN/MGNT −50% (the contrarian catches catastrophes): the same disease as COT gold | dead; retail extremes in trending markets = "the trend is alive", not a contrarian signal |
| FX momentum (TSMOM and XS, ECB 27 years) | TSMOM −0.7%/year; XS-momentum −3.9%/year t=−2.7: it became an ANTI-signal | the forex classics are dead, and not just slightly |
| Lead-lag network of coins (graph, lag 1d) | train correlations do not carry over: OOS −15bp/day t=−1.6 | dead |
| Crypto calendar slots (Bonferroni x12) | best t=−2.52 < the 2.87 threshold | noise |
| Complications of the MAX effect: family composite, funding filter | both worse than the simple factor on the final holdout (177/122 vs 215) | do not complicate what works |
| FOREX MAP (night of 2026-09-05): momentum over 27y is anti (t=−2.7); G10 carry over 25y is alive but Sharpe 0.37 with crashes of −11.5%/month; London fix: effect t≈5, remainder 0.6-1.2bp < the retail spread (month-end x2 but n=87); gotobi died out after the 2017 publication; NFP drift: empty; the EURUSD noon effect fell apart in 2024 (alpha decay live); the 21:00 rollover is stable 4/4 years but locked inside the hour of wide spreads | the whole forest has been measured | FX for retail: every beast is worth exactly the cost of catching it |
| TA on young coins (Hsu-Kuan): buying breakouts/momentum | breakout of the 20d high on coins <180d old: −1018bp/week t=−2.7 (!); momentum on old coins −188 t=−3.5 | TA in crypto significantly ANTI-works; the money of TA buyers is taken by our MAX short leg |
| Monster v2 following the Gu-Kelly-Xiu canon (depth 3, 800 trees, seed ensemble) | +162bp t=2.3 versus +169 for v1 and +215-252 for the simple MAX factor | complication loses to simplicity for the 3rd time; one fat factor > ML wrappers |
| Home-made FX ML (GBM, hourly features, 71k obs., 24 OOS months, spread) | accuracy 50.5%, "confident" trades −0.66bp t=−3.65; Meese-Rogoff reproduced; arXiv-2026 (forecast collapse) confirms it theoretically | price-based ML on forex is closed forever |
| The same rig on crypto (BTC/ETH/SOL, 108k hours) | 50.1-50.3%, gross t<0.5 | SINGLE LAW: time series are dead in all markets; information lives in the CROSS-SECTION (our duck t=3.7 with the same rig) |
| MOEX: empirical intraday vol seasonality (deseasonalization + a seasonal shift of the target) | Δcorr −0.002 against a pre-declared criterion of ≥+0.05 (SBER/GAZP/LKOH); the RV windows already carry the seasonal level | dead; the MOEX levers left are cross-asset, futures OI and the real-time feed |

Straddle: 3572 signals, 15 coins, an oracle with perfect vol timing. Result:
there is no directional holy grail; the whole battle is against execution
costs.

---

## What survived (weak but real; all of it is "forced flow")

| What | Why it works | Status |
|---|---|---|
| Funding carry (funding_neutral, korea_desk) | retail pays for the imbalance, we collect it | live |
| ls_ratio: a contrarian signal on traders' long/short positioning (parameters private) | the crowd is overheated → contrarian, confirmed OOS | live (a wider universe loses OOS) |
| STORM: detector of volatility onset (parameters private) | vol is predictable, AUC 0.92 (not direction!). *Note added December 2026: this AUC came from a label that leaked future data; after the fix the correlation was 0.38 to 0.68, see the git history of the private repository* | live, Telegram alert |
| ML funding filter (shadow A/B) | screens out weak funding entries | shadow, verdict in 2 weeks |
| DSR / volume bars | tools against curve-fitting/fat tails | in production |

**Key point:** none of the survivors predicts direction. We make money on
flow and on volatility, and we do not guess the side in its pure form.

## DEX night 2026-09-04: naive pump.fun dev tracking is DEAD
Hypothesis: a creator wallet with past successes predicts the success of a
new token ("follow the star dev"). Case-control: 150 fresh graduates versus
250 random launches, each dev's history via
frontend-api-v3.pump.fun/coins?creator=.
- The dev had >=1 past graduation: cases 26.7% vs control 27.2%. Odds ratio
  x1.0, z=-0.12. ZERO signal.
- Reason: serious teams take a FRESH wallet for every launch, so the public
  "same wallet" link is structurally empty; the real link (who funded the
  wallet) = the transfer graph, which is expensive.
- Side finding (NOT an edge by itself, a feature for the curve ML): 77% of
  the launch flow is spam factories (>=5 coins per dev), and they hardly
  ever graduate; 65% of graduations come from first-time wallets (12% of the
  flow). A newcomer is ~5.4x on P(graduation), a factory ~0.34x.

## KOL following (Telegram channels): an empirical data point, 2026-09-04
On request, the full track record of a public Telegram channel (May to
September 2026) was priced. Measured with TWO
metrics:
- "marriage" (market cap now vs market cap at the call): 9/9 dead or
  -37..-99%.
- "in and out" (the peak AFTER the call; a perfect exit is the upper bound):
  four called tokens peaked at x2.01 (after 4 days), x1.77, x1.32 and x1.04;
  four presales did NOT release a token = -100%, no way out. An equal entry
  into every call with PERFECT exits = -36%/call: the outcome is decided by
  the hundred-thousand presales, not by the pumps. Exit windows are hours;
  exiting in profit = selling before the other subscribers.
The scheme: paid hype-building for presales ("+20% allocation through the
manager"), subscribers = exit liquidity. The method for evaluating any
channel from now on: peak after the call, not buy-and-hold. This confirms
the grave of naive dev tracking: a mediocre KOL channel is not a signal but
anti-selection. Test idea #6 (KOL sniping) only on channels with a provable
forward track record, if any turn up.

## Moon phase vs BTC / gold / EURUSD, 2026-09-04 (for fun, but honestly)
Metric set before the run: mean daily return in the new-moon half of the
synodic cycle vs the full-moon half; the bar for 6 trials is |t|>=2.5.
- BTC (6 years): +13.8 vs +7.4bp, t=0.52: noise.
- Gold (58 YEARS of LBMA, 715 cycles): +3.1 vs +3.4bp, t=-0.15: a textbook
  zero.
- EURUSD (28 years): +1.4 vs -1.5bp, t=+2.13: BELOW the bar; the expected
  maximum |t| from pure luck over 6 tests is ~2.1. A model example of a
  chance finding in a search; economically, 1.4bp/day < the spread.
Conclusion: the Moon is not tradable. The value of this entry is calibrating
the protocol: without a bar declared in advance, the EURUSD tail would have
looked like an "edge".

## LESSON: "time to ATH" is a forbidden feature (2026-09-04, DEX)
The proxy "the coin took >=30 min to reach its peak" = look-ahead: a late
ATH is the definition of a winner (it kept making highs), an early ATH is
the definition of a corpse. The filter's "backtest" gave 28/29 wins and
$100->$1.8M in 9h: a diagnosis of circularity, not an edge. The 96.3%
"organic" conversion announced earlier is partly inflated by the same
mechanism. The tradable formulation (the coin's age at the MOMENT of the
breakout) is legitimate, but its strength is unknown: only a forward test
measures it (the v3 bank in the side-by-side paper test). A relative of the label
leakage in storm.
ADDENDUM (same day): pump.fun's ath_market_cap is contaminated by PHANTOM
WICKS: in a dead pool, a single trade prints a price with wild slippage
(PONS: "ATH $232M" with pool liquidity of $2.8k). Selling into such a "peak"
was never possible. Consequence: ANY backtest of DEX memecoins on ATH or on
candles of dead pools is inflated by phantoms; minute candles are also blind
to the hidden phase of the curve and to intra-minute waterfalls. The only
clean source of trajectories is our own live recording (the duck's ws trade
stream). Forward testing is not a preference but the only measuring
instrument available.

## "Organic by age" (v3 filter of the DEX duck): the axis is dead, 2026-09-05
Direct measurement from the collector snapshots (not the ATH proxy!): out of
576 coins that survived to +6h, MATURE 50k breakouts (after minute 60):
ZERO; breakouts in minutes 10-60: 2 (both missed 100k). Run-ups (<10 min):
99; 88% reached 100k by ATH (wicks!), 28% are alive. Conclusion: a 50k
breakout on pump.fun is an event of the first minutes; the "age >=30m"
filter selects the empty set, and its "preserved bank" is the absence of a
market, not wisdom. The early 29%/96% organic figures are an artifact of the
forbidden circular time-to-ATH feature. The live axis for v5: the CHARACTER
of the run-up (speed 20k->50k, evenness of volume, unique buyers). The
incubator is kept as a detector of the rarest mature breakouts.

## "Born with a dowry" (entry at birth, dowry >=60 SOL): DEAD, 2026-09-05
The pretty absolute picture (100% graduations, "41% whales 800k+", EV +116%)
turned out to be the third scale artifact of the day: instant graduates are
PRINTED at $100-200M market cap with a tiny free float. In relative
multiples from the price at +10m (n=82): 54% killed x<0.05, 33% sideways,
11% x1.5-3, 1% x3-8, ZERO x8+. Median x0.03, mean x0.60 -> EV ~ -44%/trade
before costs. There is no buyable upside: the dev sells their print to us.
Paper trading caught the absurdity on the very first trade (WOFI entry at a
"$180M cap", $0 lost); the dex_birth_paper bot was stopped before it started
counting toward the score. LESSON: check any $ metrics of DEX memecoins in
relative multiples from the observed price; absolute market caps in this
market lie in three ways (wicks, ATH, prints).

## DEX night 2 (2026-09-05): three quick graves
1. THE GRADUATION MOMENT (buying the migration): 130 migrations, 57% killed,
   36% sideways, 0.8% reach x2+, ladder EV -31%/trade. Migration = exit
   liquidity for the curve snipers, not a rocket launch.
2. LP KIOSK on the survivors: the best pools make 0.4%/day in fees (V/L 1-2,
   not 25); the frantic turnover lives on the curve, where LP is impossible;
   a mature pool is quiet. Plus IL when a token is killed. Dead for "x2 in 2
   days".
3. CROSS-ROUTE ARB: 3 "negative" cycles out of 1004 = quote latency, not
   arb. Jupiter eats the gaps before we get to them.

## DEX duck v2 (naked 50k breakout): BURIED BY THE FORWARD TEST, 2026-09-05
The pre-registered criterion (>=40 trades, WR<45% = death) triggered within
~a day: 48 trades, WR 23%, bank $500 -> $6. The US session did not change
the flow: a conveyor of schemes at any hour. Related: v4 (re-entries) also
loses on this flow ($214; re-breakouts die within seconds after the re-entry
= the second pump of the scheme); the best exit is a ladder x3/x5+800k ($336
versus -$143 for a fixed take-profit), but the exit does not save a dead
entry. CONCLUSION OF THIS BRANCH: the breakout edge, if it exists, lives
only in entry selection; the only untested entry is diamonds (v5, domain 30+
days), verdict in 3-4 days.

## Smart-money wallets (hypothesis #2 of the DEX map): DEAD, 2026-09-05
Helius dig (a personal API key): early buyers (first 150 tx) of 95 breakout
coins, 3355 wallets. There are no selective shooters: the top "3 winners / 0
corpses" is the luck you would expect from a search of this size; validating
its FULL history: 60 buys, 20% alive (a solid sniper, not an oracle); the
rest of the top are mass swarms (they buy 2/3 of all breakout coins, win
share = base rate). The reason is the same as with dev tracking: those in
the know rotate wallets, so the public trail is empty. The weak form
(copying the 20% sniper) falls short of the diamond signal. Caveats: one
day, 12 winners in the cohort.
The DEX hypothesis map is closed: of the original 10, only "diamonds" (v5,
forward test running) and the queue of new venues are alive.

## Diamond ENTRY (v5 book): VERDICT WITHDRAWN 2026-09-05 (it was premature)
Domain 30-400d + matching the project = a genuine diamond signal is real,
BUT unreachable for entry: 24/24 diamond breakout coins were ALREADY >50k by
minute 10, most of them straight at MILLIONS in market cap (PONS 122M/569M,
NTDA 15M, ARROW 52M: the same print as with "born with a dowry"). Breakout
detection catches 0%. Entry "at birth at the current cap" = buying an
already printed price (a relative of dowry, relative EV -44%). The "now"
column: almost all 24 -> $2k (collapsed), a handful alive (NTDA/ARROW/part
of PONS = 3-4 factory teams). METHOD ERROR (acknowledged): the first test measured the
binary proxy "do we catch the 50k breakout" = 0% and declared it dead.
HONEST P&L test (entry by cap, ladder to the peak, portfolio including the
corpses): entry by cap at +10m -> x0.93 (a loss, the winner is already in
the millions); BUT entry at 200k -> x135, 500k -> x55, 800k -> x35 (n=2, but
the effect is gigantic). The 200-800k entry window lives in the FIRST 1-2
MINUTES; our early snapshot at +10m = the train has left. MISSING LINK:
minute snapshots at 0-2m of diamond births (being collected). Process
lesson: a verdict on a candidate only after computing the MONEY over the
whole population, not after a proxy metric.
