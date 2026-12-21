#!/usr/bin/env python3
"""Why was the rule levered in 2022, and would an inflation / Fed-hiking rule have helped?

Rule (monthly): defensive (40% SPY + 60% Treasuries, T-bills while CPI > 4%) when the
S&P is below its 200-day and the score is <= 0; otherwise 60% SPY + 40% 3x. Above the
200-day the rule is risk-on whatever the score, and inflation only picks the safe asset.

Tested here: macro overrides applied at month-ends while the rule is risk-on:
    -> "no 3x"   : 100% SPY instead of 60% SPY + 40% 3x
    -> "half 3x" : 80% SPY + 20% 3x
    -> "defensive": the defensive book
triggered by known CPI inflation (2-month publication lag) and/or Fed hiking, plus the
re-entry band from grace_study.py. For the score breakdown at any date run
    node export_signals.js --explain 2022-03-31 2022-11-30

    python inflation_study.py      -> report/INFLATION.md
"""
import os, sys
import numpy as np
import pandas as pd

from market import build_panel
from engine import Config, run, metrics, decision_mask, fed_hiking

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "report")
START = "1962-02-01"
ON, OFF = (.6, .4, 0, 0), (.4, 0, .6, 0)
NO3X, HALF3X = (1, 0, 0, 0), (.8, .2, 0, 0)
ERAS = {"1962–89": ("1962-02-01", "1989-12-31"), "1990–2008": ("1990-01-01", "2008-12-31"), "2009–20": ("2009-01-01", "2020-12-31")}
LAST5 = ("2021-12-20", None)


def infl(th):
    return lambda q: q["infl"].fillna(0).values > th


def hiking_daily(q):
    """Daily fed funds > 0.25pp above its level 63 trading days earlier (engine.fed_hiking)."""
    return fed_hiking(q, 63)


def hiking_avg(q):
    """1-month average fed funds >= 0.20pp above the same average 3 months earlier (robust to pre-2008 daily noise)."""
    f = q["ff"].ffill().rolling(21, min_periods=10).mean()
    return ((f - f.shift(63)) >= 0.002).fillna(False).values


def both(a, b):
    return lambda q: a(q) & b(q)


def plan(entry_band=0.0, delever=None, out=None):
    def fn(q, cfg):
        me = decision_mask(q.index, "M")
        sp, ma, sc = q["sp"].values, q["ma200"].values, q[cfg.score_col].values
        dl = delever(q) if delever else np.zeros(len(q), bool)
        ot = out(q) if out else np.zeros(len(q), bool)
        below = sp[0] < ma[0]

        def pick(i):
            if below and sc[i] <= 0:
                return 2
            return 2 if ot[i] else (4 if dl[i] else 0)
        res = np.full(len(q), -1, dtype=np.int8)
        reg0 = pick(0)
        for i in range(len(q)):
            if me[i]:
                rel = sp[i] / ma[i] - 1
                if below and rel > entry_band:
                    below = False
                elif not below and rel < 0:
                    below = True
                res[i] = pick(i)
        return res, reg0
    return fn


def evaluate(p, fn, mid=NO3X):
    cfg = Config(weights=dict(bull=ON, cautious=ON, defensive=OFF, crisis=OFF, boost=mid), start=START, infl_cap=0.04, plan_fn=fn)
    eq, held, st = run(p, cfg)
    m = metrics(eq, p["ret_cash"])
    for k, (a, b) in list(ERAS.items()) + [("last5", LAST5)]:
        w = eq.loc[a:b] if b else eq.loc[a:]
        m[k] = (w.iloc[-1] / w.iloc[0]) ** (365.25 / (w.index[-1] - w.index[0]).days) - 1
    for y in (2022, 2023):
        m[y] = eq.loc[:f"{y}-12-31"].iloc[-1] / eq.loc[:f"{y - 1}-12-31"].iloc[-1] - 1
    m["eq"], m["held"] = eq, held
    return m


def pct(v, d=1, sign=False):
    return f"{100 * v:+.{d}f}" if sign else f"{100 * v:.{d}f}%"


VARIANTS = [
    ("Current rule", {}, NO3X),
    ("Inflation > 4% and Fed hiking (daily rate) → defensive", dict(out=both(infl(.04), hiking_daily)), NO3X),
    ("Inflation > 4% and Fed hiking (daily rate) → no 3x", dict(delever=both(infl(.04), hiking_daily)), NO3X),
    ("Inflation > 4% and Fed hiking (1-month avg) → defensive", dict(out=both(infl(.04), hiking_avg)), NO3X),
    ("Inflation > 4% and Fed hiking (1-month avg) → no 3x", dict(delever=both(infl(.04), hiking_avg)), NO3X),
    ("Fed hiking, any inflation (1-month avg) → no 3x", dict(delever=hiking_avg), NO3X),
    ("Inflation > 4% → defensive", dict(out=infl(.04)), NO3X),
    ("Inflation > 3% → no 3x", dict(delever=infl(.03)), NO3X),
    ("Inflation > 4% → no 3x", dict(delever=infl(.04)), NO3X),
    ("Inflation > 4% → half 3x", dict(delever=infl(.04)), HALF3X),
    ("Inflation > 5% → no 3x", dict(delever=infl(.05)), NO3X),
    ("Re-entry needs 2% (grace_study.py)", dict(entry_band=.02), NO3X),
    ("Re-entry 2% + inflation > 4% → no 3x", dict(entry_band=.02, delever=infl(.04)), NO3X),
    ("Re-entry 2% + inflation > 4% → half 3x", dict(entry_band=.02, delever=infl(.04)), HALF3X),
]


def timeline(p, base):
    """Month-ends from Dec 2021 to Feb 2023: what the rule saw and what happened next month."""
    q = p.loc[START:]
    me = pd.Series(decision_mask(q.index, "M"), index=q.index)
    days = me[me].loc["2021-12-01":"2023-02-28"].index
    eq, held = base["eq"], base["held"]
    spx = (1 + q["ret_spx"]).cumprod()
    f = q["ff"].ffill()
    rows = []
    for i, d in enumerate(days):
        nxt = me[me].index[me[me].index.get_loc(d) + 1]
        book = "60% SPY + 40% 3x" if held.loc[q.index[q.index.get_loc(d) + 1]] <= 1 else "40% SPY + 60% T-bills"
        rows.append((d, q.sp[d] / q.ma200[d] - 1, q.score[d], q.infl[d], f[d], f.iloc[max(0, q.index.get_loc(d) - 63)],
                     book, eq[nxt] / eq[d] - 1, spx[nxt] / spx[d] - 1))
    return rows


def main():
    os.makedirs(OUT, exist_ok=True)
    p = build_panel()
    res = [(n, evaluate(p, plan(**kw) if kw else None, mid)) for n, kw, mid in VARIANTS]
    base = res[0][1]
    base_def = float(((base["held"] >= 2) & (base["held"] <= 3)).mean())
    for n, m in res:     # share of days the override changed the book (to "no/half 3x", or extra defensive time)
        m["macro_time"] = float((m["held"] == 4).mean()) + max(0.0, float(((m["held"] >= 2) & (m["held"] <= 3)).mean()) - base_def)
    worst = {n: min(m[k] - base[k] for k in ERAS) for n, m in res}
    L = ["# 2022: why the rule was levered, and would an inflation rule have helped?\n",
         f"_Generated by `backtest/inflation_study.py` · {START[:4]}–{p.index[-1].year} · data through {p.index[-1].date()}._\n",
         "The rule goes defensive only when the S&P is below its 200-day **and** the score is ≤ 0. Above the 200-day it holds "
         "60% SPY + 40% 3x whatever the score, and inflation only decides T-bills vs Treasuries for the safe part. The score "
         "has no direct inflation input. Its Fed signal turns negative once the Fed actually hikes, and its yield-curve signal "
         "once the curve inverts.\n",
         "## What the rule saw at each month-end\n",
         "| Month-end | S&P vs 200-day | Score | CPI inflation (known) | Fed funds (3 months earlier) | Book for next month | Rule next month | S&P next month |",
         "|---|---|---|---|---|---|---|---|"]
    for d, rel, sc, inf, ff, ff0, book, r, s in timeline(p, base):
        L.append(f"| {d:%b %Y} | {pct(rel, 1, True)}% | {'0' if sc == 0 else f'{sc:+g}'} | {pct(inf)} | {100 * ff:.2f}% ({100 * ff0:.2f}%) | {book} | "
                 f"{pct(r, 1, True)}% | {pct(s, 1, True)}% |")
    L += ["\n_Score components at any date: `node export_signals.js --explain YYYY-MM-DD ...`._\n",
          "## Macro overrides tested\n",
          "Each override applies at month-ends while the rule would be risk-on. **No 3x** = 100% SPY, **half 3x** = 80% SPY + "
          "20% 3x, **defensive** = the defensive book. Inflation is CPI year-over-year as published (2-month lag). \"Worst era\" "
          "is the worst CAGR change vs the current rule across 1962–89, 1990–2008 and 2009–20, so the recent years that "
          "prompted the question can't drive it.\n",
          "| Variant | CAGR | Sharpe | Max DD | 1973–74 | 2022 | 2023 | Δ 1962–89 | Δ 1990–2008 | Δ 2009–20 | Worst era | Last 5 yrs | Time overridden |",
          "|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for n, m in res:
        L.append(f"| {n} | {pct(m['cagr'], 2)} | {m['sharpe']:.2f} | {pct(m['maxdd'], 0)} | {pct(m['dd_1973-74'], 0)} | "
                 f"{pct(m[2022], 0)} | {pct(m[2023], 0)} | {pct(m['1962–89'] - base['1962–89'], 1, True)} | "
                 f"{pct(m['1990–2008'] - base['1990–2008'], 1, True)} | {pct(m['2009–20'] - base['2009–20'], 1, True)} | "
                 f"{pct(worst[n] if abs(worst[n]) >= 5e-4 else 0.0, 1, True)} | {pct(m['last5'])} | {pct(m['macro_time'], 0)} |")
    open(os.path.join(OUT, "INFLATION.md"), "w").write("\n".join(L) + "\n")
    print("\n".join(L))


if __name__ == "__main__":
    sys.exit(main())
