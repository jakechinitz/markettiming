# Leveraged timing backtest

Backtests the dashboard's timing signal driving a book of **S&P 500, 3x daily-reset S&P (UPRO-style), 10-year
Treasuries, T-bills, and optional S&P puts**, and searches for the Pareto-best allocation under a hard cap of
**60% of the book in 3x**.

Results: **[report/REPORT.md](report/REPORT.md)**. The plan's rule vs the S&P over every period: **[report/PERIODS.md](report/PERIODS.md)**.

## Setup (once, on your PC)

Needs Node 18+ and Python 3.9+.

```bash
cd backtest
npm install                                # SheetJS, to read Shiller's spreadsheet
pip install numpy pandas matplotlib
node export_signals.js                     # dashboard signal history -> data/signals.csv, data/aux.json  (~20 s)
python fetch_data.py                       # market history (Yahoo)  -> data/yahoo_*.csv              (~30 s)
python nowcast_data.py                     # nowcast inputs (FRED: CPI parts, gasoline, claims, Z.1)
```

Re-run those two each month to bring the data up to date. `data/` is git-ignored.

## Use

```bash
python market.py                           # build the panel + validate simulated 3x / bonds vs UPRO, SSO, IEF, VFITX
python run.py --on 1,0,0,0 --off 0,0,1,0   # one policy: weights are SPY,3X,BOND,CASH
python run.py --on .6,.4,0,0 --off 0,0,1,0 --puts riskon --put-otm .2 --put-cover .5 --plot out
python run.py --help                       # every option (put rules, inflation switch, daily checks, dates, stress)
python study.py                            # regenerate the whole study -> report/  (~1 min on 4 cores)
python nowcast_eval.py                     # score the dashboard's nowcasts out of sample -> report/NOWCAST.md
python rsi_study.py                        # does an RSI "buy oversold" rule help? -> report/RSI.md (~3 s)
python frequency_study.py                  # check weekly / twice a month / daily instead of monthly? -> report/FREQUENCY.md
python periods.py                          # the rule vs the S&P: trailing, decades, eras, rolling, every year -> report/PERIODS.md
python grace_study.py                      # more grace around the 200-day? is the score adding anything? -> report/GRACE.md
python inflation_study.py                  # why levered in 2022? inflation / Fed-hiking overrides -> report/INFLATION.md
node export_signals.js --explain 2022-03-31 # the score's components on any date
node export_signals.js --components         # month-end components -> data/components.csv (for signal_study.py)
node export_signals.js --lags               # the score with a perfect nowcast and 1-3 months of foresight -> data/lags.csv (for crash_study.py)
python signal_study.py                     # how much signal is in the score itself, apart from the 200-day? -> report/SIGNAL.md
python alpha_study.py                      # alpha in the score alone? ways to use leverage, an inflation component -> report/ALPHA.md
python simple_study.py                     # the simplest rule that works: a ladder from buy-and-hold to the full rule -> report/SIMPLE.md
python versus_study.py                     # the strategy vs the 200-day rule: what the score adds, on downside measures and crash by crash -> report/VERSUS.md
python crash_study.py                      # does the score know a real crash from a dip, and when it is over -> report/CRASH.md
python pareto_study.py                     # return-versus-drawdown frontier over risk-on book, risk-off book, safe asset and signal -> report/PARETO.md
```

`run.py` also prints the regime the latest data implies and the target book at the next month-end.

## How it works

| File | Role |
|---|---|
| `export_signals.js` | Loads the dashboard's own `config.js`, `data.js` and `strategy.js` in Node and exports the **lag-aware composite score** (`Strategy.computeLaggedScore`) for every trading day since 1950. The signal is not re-implemented, so the backtest uses exactly what the live tool computes. FRED series come from the dashboard's pre-fetched files. |
| `fetch_data.py` | S&P total return (^SP500TR), 10y yield (^TNX), 3-month bill (^IRX), VIX term structure, and real funds used only for validation. |
| `market.py` | Builds daily returns. **3x** = 3×S&P − 2×(fed funds + 0.75%) − 0.91% fee, reset daily; it tracks real UPRO within 0.2%/yr since 2009. **Bonds** = 10y constant-maturity Treasury total return rebuilt from the yield. Pre-1988 S&P total return adds Shiller dividends. |
| `engine.py` | Exact daily engine. The regime (bull / cautious / defensive / crisis, same rules as the dashboard) is decided at the month-end close and traded the next day. It charges 5 bp per unit of turnover and models put purchases, marking, expiry and rolls. |
| `search.py` | Vectorised search over regime→allocation maps, used to trace the frontier. |
| `study.py` | Validation, frontier, out-of-sample test, stress tests, charts and the report. |
| `rsi_study.py` | Tests RSI "buy oversold" overlays on the rule (month-end, intramonth and dip-boost variants, threshold sweeps, an event study) → [report/RSI.md](report/RSI.md). |
| `frequency_study.py` | Checks the signal weekly (each weekday separately), twice a month or daily instead of monthly, including exit-only and re-entry-only versions → [report/FREQUENCY.md](report/FREQUENCY.md). |
| `nowcast_data.py`, `nowcast_eval.py` | Pseudo-real-time scoring of the dashboard's CPI, unemployment and equity-allocation nowcasts (old rule vs new model) → [report/NOWCAST.md](report/NOWCAST.md). |

**Put pricing.** Black-Scholes with an implied-vol surface:
- Term structure fitted to the real VIX/VIX3M/VIX6M 2008–2026 (2.3 vol-pt error).
- Skew fitted to 1,086 live SPY put quotes.
- Rebuilds Cboe's PPUT protective-put index at 7.3%/yr vs 7.9% real (1986–2026), so it is slightly pessimistic for a put buyer.
- Before 1990, VIX is replaced by a realized-vol proxy.
- Not validated for strikes more than ~25% out of the money.

## Headline findings (details and caveats in the report)

1. **Shape of the optimum.**
   - At every risk level: hold equities when the dashboard is bull/cautious, adding 3x as the risk budget grows.
   - Hold **100% intermediate Treasuries** when it is defensive/crisis.
   - Four-regime maps don't beat this two-level map.
2. **Timing beats static exposure out of sample.**
   - Books chosen on 1962–1999 beat equally-risky static mixes by 2–6 pts/yr over 2000–2026, with smaller drawdowns.
3. **The dashboard composite vs the plain 200-day rule.**
   - The composite adds roughly 0.4–0.6%/yr over the 200-day rule.
   - The 200-day rule is the honest floor, because the composite was designed with hindsight.
4. **Monthly decisions beat daily ones.**
   - Daily checks cut the worst day but whipsaw away 1.5–3%/yr.
   - Holding less 3x buys the same drawdown more cheaply.
5. **Puts are insurance, not alpha.**
   - The only real job puts do is cover the one-day gap that monthly timing can't see. At the 60% cap, a 1987 repeat is about −42% in a day, or about −15% with full put cover.
   - At fair prices they cost about what cutting 3x does. If option prices run 25% richer, cutting 3x is clearly better.
6. **Inflation switch (`--infl-cap .04`).**
   - Holds T-bills instead of bonds while CPI is above 4%.
   - Costs about 0.4%/yr long-run and cuts 2022-type (stocks and bonds down together) drawdowns by 4–6 pts.
7. **RSI "buy oversold" doesn't help the rule** ([report/RSI.md](report/RSI.md)).
   - Buying oversold readings while the rule is defensive never helped. Three versions cost 0.6–2.0%/yr and deepened the 2000–02, 2008 or 2020 drawdowns; the rest were within noise.
   - The only rule that added more than noise is a Connors-style boost to 60% 3x on 2-day RSI dips while the trend is up: about +0.6%/yr of real timing, concentrated in 1980–1999. It needs daily attention (~15 extra trades a year), and its worst drawdown and worst day are a little deeper.
8. **Checking weekly instead of monthly doesn't help** ([report/FREQUENCY.md](report/FREQUENCY.md)).
   - Weekly checks average about 0.9%/yr less than monthly (12.8–14.2% depending on the weekday) and switch about twice as often, mostly on whipsaws.
   - Weekly would have helped over the last 5 years (about 9%/yr vs 6%), but lost more over 1990–2008 (about 10.6% vs 12.8%).
   - The only robust gain from checking more often is dodging a 1987-style crash, which takes daily checks and costs 0.6–0.9%/yr.
9. **Grace around the 200-day: only on the way back in** ([report/GRACE.md](report/GRACE.md)).
   - Exiting at the line as now, but re-entering only once the S&P is about 2% over its 200-day, added about 0.7%/yr overall and was roughly neutral or better in every era.
     - It skipped failed bear-market rallies: 1969, 2002, and April and December 2022.
     - It cost about 2% when it delayed a real recovery by a month (2019, 2020).
     - Without 2022 it adds only about 0.25%/yr.
   - Grace on the way out (needing a 2–5% break, symmetric bands, two-month confirmation) helps the last 5 years but costs 2–6 pts/yr in some earlier era.
   - The score changes the 200-day call in about 6% of months and adds about 0.4%/yr.
10. **2022 and inflation** ([report/INFLATION.md](report/INFLATION.md)).
    - Above its 200-day the rule holds 3x whatever the score, and inflation only picked T-bills vs Treasuries. In January 2022 the score was +1.5: the Fed hadn't hiked yet (March 16) and the curve hadn't inverted (July).
    - "Inflation > 4% and Fed hiking → defensive" adds 0.6–1.3%/yr over 65 years (mostly the 1970s) but barely helps 2022 (−29% vs −35%): the selloff began before the first hike, and it misses most of the 2023 rally.
    - "No 3x while inflation > 4%" has about the same 65-year return with a higher Sharpe (0.55 vs 0.52) and cuts 2022 to −20%.
    - Combined with the 2% re-entry band: 14.6%/yr, Sharpe 0.57, 2022 −12% (S&P −18%), last 5 years 11.1% vs 6.1%. Neither change costs more than 0.5%/yr in any era before 2021.
11. **Most of the timing value is the 200-day** ([report/SIGNAL.md](report/SIGNAL.md)).
    - Used alone as the switch, the score (with or without the 200-day inside it) is no better than the plain 200-day, and has a lower Sharpe and deeper crashes.
    - Its information sits at the extremes and is mostly about risk. At ≤ −3 the S&P's next month averaged about −1%/yr with a 47% chance of a 10% drop within 3 months; at ≥ +2.5 it averaged 15%/yr with a 6% chance.
    - Since 2000 the valuation and allocation signals have been negative most months, so they act like a constant, not a signal.
    - As a filter on the 200-day the score adds about 0.4%/yr. Unemployment carries it (−0.8%/yr if dropped); VIX and Fed policy slightly hurt.
12. **The score has little signal of its own, mostly about risk, and no leverage structure beats the plain rule** ([report/ALPHA.md](report/ALPHA.md)).
    - With no leverage and no 200-day input, de-grossing SPY when the other seven signals sum to −1 or lower: 10.5%/yr, Sharpe 0.49, max DD −35% (always SPY: 10.5%, 0.42, −55%), better than 94% of the same signal shifted in time. No threshold reaches 95%, it trailed always holding SPY when picked on one half of history and tested on the other, and combining it with the 200-day adds almost nothing to the 200-day.
    - Month by month the rest of the score does not forecast returns (t = 1.1) but does forecast volatility. It separates months below the 200-day into harmless and dangerous ones; above the 200-day it barely matters.
    - More leverage buys return and drawdown in proportion (rule at 1.0x / 1.8x / 2.2x risk-on: 11.3% / 14.3% / 15.5% with max DD −33% / −55% / −65%). Using the score as a leverage dial ranges from −0.6 to +0.3%/yr against the plain rule at the same exposure, and is not reliable out of sample. Score-only tiers, proportional sizing and 3x + Treasuries add nothing.
    - An inflation component (CPI YoY > 3% → −1, 2–3% → 0, 1–2% → +1) adds 0.4–0.7%/yr to the rule and beats 87–96% of shifted histories. It does not change 2022 or the last 5 years. Timed on the real CPI release calendar (`infl_pub` in the panel) rather than the 2-month lag.
13. **The simplest rule that works** ([report/SIMPLE.md](report/SIMPLE.md)).
    - Almost all of the result is the 200-day switch: leverage with no switch 11.8%/yr with an −84% drawdown; with the switch 13.9%, −52%, ahead of SPY in 7 of 7 decades and 88% of 10-year stretches.
    - Adding a 2% re-entry band: 14.5%, Sharpe 0.55, fewer switches. Adding the score filter as well: 15.0%. The score is worth 0.4–0.6%/yr.
    - The band was roughly neutral before 2022 and paid off in 2022–23 (last 5 years 11.0% against 6.1%).
    - The −52% to −55% drawdown is October 1987 and comes from the leverage, not the rule; the same rule at 1.4x: 13.0%, −43%.
14. **What the score adds to the 200-day + 2% re-entry rule** ([report/VERSUS.md](report/VERSUS.md)).
    - With the score (the strategy) 15.0%/yr, without it 14.5%; Sharpe and Sortino are the same. The strategy's drawdowns are deeper and longer (ulcer index 14.3% against 12.5%).
    - The 200-day rule with a 1.95x risk-on book has the strategy's average exposure and return.
    - The score kept the strategy levered in 29 dips below the 200-day; it came out ahead in 18. In bear markets the score never got it out earlier and kept it in longer in 4 of 13.
    - The two rules have held the same book since 2015.
15. **Does the score know a real crash from a dip, and when it is over?** ([report/CRASH.md](report/CRASH.md)).
    - At a 200-day break it does: score above 0, the S&P fell 3.6% further on average; −4 or lower (September 2000, November 2007, October 2023), 32%.
    - Acting on the crash call (all Treasuries for the whole stretch if the score was −3 or lower at the break) lifts the strategy from 15.0% to 15.6%/yr and 2008 from −33% to −18%. Nearly all of the gain is 2000–02 and 2007–09. Not adopted: it breaks the 40% SPY floor.
    - An oracle that knew which breaks were real would make 19.0%. The score is 0 or lower at 12 of the 13 real crashes but also at 20 of the 27 dips.
    - A perfect nowcast, or 1–3 months of foresight on the monthly data, does not improve the rule (14.0–14.6% against 15.0%).
    - It does not call the bottom (re-levering when the score turns up: 11.6–13.4%, drawdowns to −83%), and a positive score at re-entry was followed by weaker returns than a negative one.
16. **The return-versus-drawdown frontier** ([report/PARETO.md](report/PARETO.md)): 504 versions varying the risk-on book, the risk-off book, the safe asset and the signal. Drawdowns are the worst at any point on daily closes.
    - The frontier is close to a straight line set by the amount of 3x: about 0.9 points of return per 5 points of worst drawdown. Sharpe (0.54–0.57) and Sortino (0.75–0.80) barely move along the strategy's leverage ladder; SPY is 0.42 and 0.59.
    - The strategy's worst drawdown is −55% (October 1987) and −39% outside 1987 (SPY: −55% both ways). With 60% in 3x: 16.4%/yr, −65% and −45%.
    - 1987 is not the only route to the worst case: the strategy's risk-on book held through February–March 2020 with no exit loses 51%.
    - The strategy is within 0.3 points of the frontier. Less SPY in the risk-off book and using the score each raised the return in both halves of the history.
