# Leveraged timing study: Pareto-optimal use of the dashboard signal

_Generated 2026-12-27 by `backtest/study.py` · data through 2026-12-24 · backtest window 1962–2026 (65 years)._

## 1. Are the simulated instruments realistic?

Each simulated series vs the real fund over their common history:

| Simulated | Real fund | Since | Sim CAGR | Real CAGR | Daily corr | Tracking error |
|---|---|---|---|---|---|---|
| S&P total return | SPY | 1993-02-08 | 10.71% | 10.59% | 0.985 | 3.2% |
| 3x daily (sim) | UPRO | 2009-07-06 | 31.49% | 31.69% | 0.998 | 3.2% |
| 2x daily (sim) | SSO | 2006-06-29 | 15.03% | 15.13% | 0.995 | 3.8% |
| 10y Treasury (sim) | IEF | 2002-08-07 | 2.84% | 3.39% | 0.947 | 2.5% |
| 10y Treasury (sim) | VFITX | 1991-11-05 | 4.54% | 4.46% | 0.904 | 3.7% |

Put pricing (term structure fitted to real VIX3M/VIX6M 2008–2026; skew fitted to 1,086 live SPY put quotes) rebuilds Cboe's PPUT protective-put index at **7.29%/yr vs 7.85% real** (1986–2026), i.e. slightly *pessimistic* for a put buyer.

## 2. Benchmarks

| Policy | CAGR | Max DD | Sharpe | Worst day | 2000–26 CAGR / DD | 73–74 | 1987 | 00–02 | 2008 | 2020 | 2022 |
|---|---|---|---|---|---|---|---|---|---|---|---|
| S&P 500 buy & hold | 10.53% | -55.3% | 0.42 | -20.5% | 8.2% / -55% | -45% | -33% | -47% | -55% | -34% | -24% |
| 60/40 SPY/Treasuries | 8.96% | -32.2% | 0.46 | -11.5% | 6.9% / -32% | -29% | -23% | -24% | -32% | -18% | -21% |
| Static 40% SPY + 60% 3x | 11.67% | -91.9% | 0.37 | -41.9% | 8.6% / -92% | -80% | -65% | -83% | -88% | -61% | -50% |
| Dashboard's own model (100/80/60/40% SPY, rest cash) | 10.75% | -32.9% | 0.52 | -20.5% | 8.7% / -27% | -28% | -33% | -23% | -27% | -24% | -18% |

## 3. The Pareto frontier

Every combination of a risk-on book and a risk-off book (10% steps of SPY / 3x / 10y Treasuries / T-bills, 3x capped at 60%, risk-off exposure ≤ risk-on) was searched; four-regime maps were also searched and did not beat the two-level maps by more than noise. Best CAGR at each drawdown budget, 1962–2026:

| Max DD budget | Best CAGR (dashboard signal) | Risk-on book | Risk-off book | Best CAGR (plain 200-day rule) | Static mix, same DD |
|---|---|---|---|---|---|
| -20% | **8.92%** | 50SPY+10Bond+40Cash | 10SPY+80Bond+10Cash | 8.92% | 7.88% |
| -25% | **10.40%** | 70SPY+30Cash | 100Bond | 10.25% | 8.00% |
| -30% | **11.65%** | 90SPY+10Cash | 100Bond | 11.40% | 8.49% |
| -35% | **12.26%** | 100SPY | 100Bond | 11.96% | 8.96% |
| -40% | **13.16%** | 90SPY+103x | 100Bond | 12.79% | 9.39% |
| -45% | **13.89%** | 80SPY+203x | 10SPY+90Bond | 13.57% | 9.80% |
| -50% | **14.54%** | 70SPY+303x | 103x+90Bond | 14.28% | 10.02% |
| -55% | **15.10%** | 60SPY+403x | 10SPY+103x+80Bond | 14.94% | 10.38% |
| -60% | **15.67%** | 40SPY+503x+10Bond | 100Bond | 15.53% | 10.71% |
| -65% | **16.28%** | 40SPY+603x | 10SPY+103x+80Bond | 16.06% | 11.00% |

_Fast search: daily-rebalanced sleeves, no trading costs. The exact engine below (monthly rebalancing, 5 bp costs, 3x financing at fed funds + 0.75% and 0.91% fees) lands within ~0.1–0.3%/yr of these._

**Pattern:** at every risk level the optimum is *the same shape* — hold equities (adding 3x as the risk budget grows) when the dashboard is bull/cautious, and **100% intermediate Treasuries when it is defensive/crisis**. The dashboard's composite beats the plain 200-day rule by ~0.4–0.6%/yr at equal drawdown, and both beat any static mix by 2–4%/yr.

## 4. Out-of-sample test

Books chosen using **only 1962–1999**, then run on **2000–2026**, data the selection never saw:

| In-sample DD budget | Static: book → 2000–26 | Timing: books → 2000–26 | Timing edge OOS |
|---|---|---|---|
| -25% | 50SPY+50Bond → **6.4%** / -26% | on 70SPY+20Bond+10Cash, off 100Bond → **8.4%** / -26% | +1.9 pts/yr |
| -30% | 60SPY+40Bond → **6.9%** / -32% | on 90SPY+10Cash, off 100Bond → **9.6%** / -29% | +2.7 pts/yr |
| -35% | 70SPY+30Bond → **7.3%** / -39% | on 100SPY, off 100Bond → **10.3%** / -31% | +3.0 pts/yr |
| -40% | 80SPY+20Bond → **7.6%** / -45% | on 90SPY+103x, off 100Bond → **11.3%** / -36% | +3.6 pts/yr |
| -45% | 100SPY → **8.2%** / -55% | on 80SPY+203x, off 10SPY+90Bond → **12.1%** / -39% | +3.9 pts/yr |
| -50% | 80SPY+103x+10Bond → **8.4%** / -59% | on 60SPY+303x+10Bond, off 100Bond → **12.5%** / -43% | +4.2 pts/yr |
| -55% | 90SPY+103x → **8.6%** / -63% | on 50SPY+403x+10Cash, off 100Bond → **13.3%** / -46% | +4.7 pts/yr |
| -60% | 70SPY+203x+10Bond → **8.7%** / -66% | on 40SPY+503x+10Cash, off 100Bond → **14.1%** / -50% | +5.4 pts/yr |

Timing chosen on 1962–99 beat the equally-risky static portfolio over 2000–26 at every risk level, usually with a *smaller* drawdown. Caveat: this tests the allocation choice, not the signal's design (which was built with today's hindsight). The plain 200-day rule, published decades ago, gives a lower bound that is only ~0.5%/yr worse.

## 5. The recommended ladder (≤ 60% in 3x)

Risk-off book = 100% 10-year Treasuries in every case. Decide at month-end close, trade next day.

| Policy | CAGR | Max DD | Sharpe | Worst day | 2000–26 CAGR / DD | 73–74 | 1987 | 00–02 | 2008 | 2020 | 2022 |
|---|---|---|---|---|---|---|---|---|---|---|---|
| L1  100% SPY | 12.09% | -32.9% | 0.61 | -20.5% | 10.3% / -31% | -17% | -33% | -14% | -10% | -13% | -30% |
| L2  80% SPY + 20% 3x | 13.75% | -45.4% | 0.58 | -26.8% | 12.2% / -40% | -25% | -43% | -17% | -14% | -17% | -37% |
| L3  60% SPY + 40% 3x | 15.19% | -56.4% | 0.55 | -33.9% | 13.9% / -48% | -32% | -53% | -20% | -18% | -22% | -44% |
| L4  40% SPY + 60% 3x (cap) | 16.37% | -66.0% | 0.54 | -41.9% | 15.4% / -55% | -39% | -62% | -25% | -22% | -26% | -50% |

### Mechanics that did *not* help (same risk-on books)

| Policy | CAGR | Max DD | Sharpe | Worst day | 2000–26 CAGR / DD | 73–74 | 1987 | 00–02 | 2008 | 2020 | 2022 |
|---|---|---|---|---|---|---|---|---|---|---|---|
| L1 200d only | 11.79% | -32.9% | 0.61 | -20.5% | 10.4% / -31% | -11% | -33% | -14% | -10% | -13% | -30% |
| L1 daily check | 11.03% | -31.7% | 0.56 | -6.9% | 8.2% / -32% | -22% | -18% | -14% | -10% | -14% | -29% |
| L1 off=T-bills | 10.90% | -33.9% | 0.55 | -20.5% | 8.9% / -26% | -17% | -33% | -11% | -10% | -13% | -23% |
| L1 static | 10.53% | -55.3% | 0.42 | -20.5% | 8.2% / -55% | -45% | -33% | -47% | -55% | -34% | -24% |
| L2 200d only | 13.32% | -42.6% | 0.57 | -26.8% | 12.2% / -40% | -14% | -43% | -17% | -14% | -17% | -37% |
| L2 daily check | 12.69% | -38.5% | 0.54 | -9.6% | 9.9% / -39% | -30% | -27% | -20% | -15% | -18% | -34% |
| L2 off=T-bills | 12.55% | -46.2% | 0.52 | -26.8% | 10.8% / -36% | -24% | -43% | -19% | -14% | -17% | -31% |
| L2 static | 11.36% | -70.6% | 0.39 | -26.8% | 8.9% / -71% | -60% | -45% | -63% | -70% | -44% | -34% |
| L3 200d only | 14.65% | -51.9% | 0.55 | -33.9% | 13.8% / -48% | -17% | -52% | -20% | -18% | -22% | -44% |
| L3 daily check | 14.14% | -44.9% | 0.53 | -12.4% | 11.3% / -45% | -38% | -35% | -25% | -19% | -22% | -39% |
| L3 off=T-bills | 13.97% | -57.0% | 0.51 | -33.9% | 12.5% / -44% | -32% | -53% | -27% | -18% | -22% | -38% |
| L3 static | 11.75% | -84.1% | 0.38 | -33.9% | 9.0% / -84% | -72% | -55% | -75% | -80% | -53% | -43% |
| L4 200d only | 15.77% | -60.9% | 0.53 | -41.9% | 15.3% / -55% | -20% | -61% | -24% | -22% | -26% | -50% |
| L4 daily check | 15.37% | -50.8% | 0.52 | -15.1% | 12.6% / -51% | -45% | -42% | -30% | -23% | -26% | -44% |
| L4 off=T-bills | 15.14% | -66.5% | 0.50 | -41.9% | 14.0% / -52% | -39% | -62% | -34% | -22% | -26% | -45% |
| L4 static | 11.67% | -91.9% | 0.37 | -41.9% | 8.6% / -92% | -80% | -65% | -83% | -88% | -61% | -50% |

- **Daily trend checks** do cut the worst day and, at high leverage, the max drawdown, but whipsaw costs 1.5–3%/yr. Holding less 3x and deciding monthly buys the same drawdown more cheaply (e.g. L2 monthly beats L3 daily).
- **T-bills instead of Treasuries** when risk-off costs ~1%/yr: Treasuries rallied in most equity crashes.
- **Static leverage** is catastrophic: 60% in 3x without timing had −90%+ drawdowns.

### Optional overlays

| Overlay | CAGR | Max DD | Sharpe | Worst day | 2000–26 CAGR / DD | 73–74 | 1987 | 00–02 | 2008 | 2020 | 2022 |
|---|---|---|---|---|---|---|---|---|---|---|---|
| L1 + T-bills (not bonds) when CPI > 4% | 11.50% | -33.9% | 0.58 | -20.5% | 10.1% / -26% | -18% | -33% | -14% | -10% | -13% | -23% |
| L2 + T-bills (not bonds) when CPI > 4% | 13.15% | -46.2% | 0.55 | -26.8% | 12.0% / -36% | -26% | -43% | -17% | -14% | -17% | -31% |
| L2 + gap puts, cover 0.5 | 13.41% | -40.4% | 0.58 | -19.4% | 11.8% / -38% | -24% | -38% | -16% | -14% | -15% | -36% |
| L2 + gap puts, cover 0.5, IV +25% stress | 12.69% | -40.7% | 0.55 | -19.5% | 11.0% / -37% | -24% | -38% | -16% | -14% | -14% | -35% |
| L2 + gap puts, cover 1.0 | 13.05% | -35.7% | 0.58 | -12.1% | 11.3% / -36% | -24% | -32% | -16% | -14% | -13% | -34% |
| L2 + gap puts, cover 1.0, IV +25% stress | 11.61% | -36.5% | 0.51 | -12.5% | 9.9% / -35% | -23% | -33% | -15% | -14% | -11% | -32% |
| L3 + T-bills (not bonds) when CPI > 4% | 14.58% | -57.0% | 0.53 | -33.9% | 13.7% / -44% | -33% | -53% | -20% | -18% | -22% | -38% |
| L3 + gap puts, cover 0.5 | 14.80% | -50.2% | 0.56 | -23.6% | 13.4% / -45% | -31% | -46% | -19% | -18% | -19% | -42% |
| L3 + gap puts, cover 0.5, IV +25% stress | 13.87% | -50.4% | 0.52 | -23.7% | 12.5% / -44% | -31% | -47% | -19% | -18% | -18% | -41% |
| L3 + gap puts, cover 1.0 | 14.37% | -44.2% | 0.55 | -13.8% | 12.8% / -43% | -30% | -40% | -19% | -18% | -16% | -40% |
| L3 + gap puts, cover 1.0, IV +25% stress | 12.51% | -46.3% | 0.48 | -14.1% | 11.0% / -42% | -30% | -40% | -19% | -18% | -14% | -38% |
| L4 + T-bills (not bonds) when CPI > 4% | 15.76% | -66.5% | 0.52 | -41.9% | 15.2% / -52% | -40% | -62% | -25% | -22% | -26% | -45% |
| L4 + gap puts, cover 0.5 | 15.98% | -58.7% | 0.54 | -28.4% | 14.8% / -52% | -38% | -54% | -25% | -22% | -23% | -48% |
| L4 + gap puts, cover 0.5, IV +25% stress | 14.85% | -59.2% | 0.51 | -28.4% | 13.7% / -51% | -37% | -54% | -25% | -22% | -21% | -47% |
| L4 + gap puts, cover 1.0 | 15.51% | -52.4% | 0.54 | -15.5% | 14.2% / -49% | -36% | -46% | -25% | -22% | -19% | -45% |
| L4 + gap puts, cover 1.0, IV +25% stress | 13.24% | -54.5% | 0.47 | -15.9% | 11.9% / -48% | -36% | -46% | -26% | -21% | -16% | -43% |

- **Inflation switch**: costs ~0.4%/yr over 1962–2026 but cut 2022-type drawdowns (stocks and bonds falling together) by 4–6 points; nearly free since 2000. Known CPI inflation today: **3.9%**, so it is not active (hold Treasuries) right now.
- **Gap puts** (20% out-of-the-money, 6-month, held while risk-on, on 0.5–1× the book's S&P-equivalent exposure, held to expiry) cost ~0.8%–1.3% of the book per year at cover 0.5. They are the only thing that cuts the *one-day* gap (1987 −20.5% S&P = −42% book at the 60% cap → about −15% with cover 1.0). At model prices they buy drawdown slightly more cheaply than cutting 3x does (they sit ~0.3–0.6%/yr above the frontier); if real option prices run 25% richer they are 1–2%/yr *worse* than simply holding less 3x. So: cutting 3x is the robust way to lower max drawdown; puts are insurance against the gap the monthly timing cannot see.

![frontier](frontier.png)

![ladder](ladder.png)

## 6. What this does not prove

- **The signal was designed with hindsight.** Thresholds (±1σ, 0.5pp unemployment gap, CAPE/P/IE half weights…) were chosen in 2026 looking at this same history. The 200-day-only results are the honest floor.
- **The worst drawdowns are single shocks the timing can't see**: 1987 (one day) and 2022 (stocks *and* bonds fell). At the 60% cap a repeat of 19 Oct 1987 is a ~40% one-day loss without gap puts.
- **3x funds before 2009 are simulated** (validated against UPRO/SSO since 2006–09); pre-1990 option prices use a realized-vol proxy for VIX; pre-1988 total return adds Shiller dividends to the price index.
- **Taxes are ignored.** ~3 rebalances/yr realize gains; in a taxable account that can cost 1–3%/yr. Run this in an IRA/401k if possible.
- **Leverage financing** follows short rates (fed funds + 0.75%). In a high-rate world 3x is more expensive than the 2009–2021 average.

