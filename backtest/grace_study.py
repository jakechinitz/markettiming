#!/usr/bin/env python3
"""More grace around the 200-day? And is the score doing anything beyond the 200-day?

Monthly rule: at each month-end close, defensive (40% SPY + 60% Treasuries, T-bills
while CPI > 4%) if the S&P is "below" its 200-day and the score is <= threshold;
otherwise 60% SPY + 40% 3x. "Grace" variants change what counts as below:

  band X%      a hysteresis band checked at month-ends only. Flip to "below" once the S&P closes
               X% under the 200-day, and back to "above" once it closes X% over it.
               In between, keep last month's state.
  exit X%      only the exit needs the X% (re-entry as soon as it's back over the line)
  entry X%     only the re-entry needs the X%
  confirm 2    two month-ends in a row must say defensive before switching

    python grace_study.py      -> report/GRACE.md
"""
import os, sys
import numpy as np
import pandas as pd

from market import build_panel
from engine import Config, run, metrics, decision_mask

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "report")
START = "1962-02-01"
ON, OFF = (.6, .4, 0, 0), (.4, 0, .6, 0)
WINDOWS = {"1962–89": ("1962-02-01", "1989-12-31"), "1990–2008": ("1990-01-01", "2008-12-31"),
           "2009–20": ("2009-01-01", "2020-12-31"), "Last 5 yrs": ("2021-12-20", None)}


def grace_plan(exit_band=0.0, entry_band=0.0, thr=0.0, confirm=1, use_score=True):
    def fn(q, cfg):
        me = decision_mask(q.index, "M")
        sp, ma, sc = q["sp"].values, q["ma200"].values, q[cfg.score_col].values
        below = sp[0] < ma[0]
        streak = 0
        out = np.full(len(q), -1, dtype=np.int8)
        reg0 = 2 if (below and (sc[0] <= thr or not use_score)) else 0
        for i in range(len(q)):
            if not me[i]:
                continue
            rel = sp[i] / ma[i] - 1
            if below and rel > entry_band:
                below = False
            elif not below and rel < -exit_band:
                below = True
            want = below and (sc[i] <= thr or not use_score)
            streak = streak + 1 if want else 0
            out[i] = 2 if streak >= confirm else 0
        return out, reg0
    return fn


def evaluate(p, fn):
    cfg = Config(weights=dict(bull=ON, cautious=ON, defensive=OFF, crisis=OFF), start=START, infl_cap=0.04, plan_fn=fn)
    eq, held, st = run(p, cfg)
    m = metrics(eq, p["ret_cash"])
    yrs = (eq.index[-1] - eq.index[0]).days / 365.25
    m["switches"] = (held >= 2).astype(int).diff().abs().sum() / yrs
    m["defensive"] = float((held >= 2).mean())
    m["held"] = held
    for k, (a, b) in WINDOWS.items():
        w = eq.loc[a:b] if b else eq.loc[a:]
        m[k] = (w.iloc[-1] / w.iloc[0]) ** (365.25 / (w.index[-1] - w.index[0]).days) - 1
    return m


def pct(v, d=1, sign=False):
    return f"{100 * v:+.{d}f}" if sign else f"{100 * v:.{d}f}%"


VARIANTS = [
    ("Current rule", {}),
    ("Band 1%", dict(exit_band=.01, entry_band=.01)),
    ("Band 2%", dict(exit_band=.02, entry_band=.02)),
    ("Band 3%", dict(exit_band=.03, entry_band=.03)),
    ("Band 4%", dict(exit_band=.04, entry_band=.04)),
    ("Band 5%", dict(exit_band=.05, entry_band=.05)),
    ("Exit needs 2% (re-enter at the line)", dict(exit_band=.02)),
    ("Exit needs 3% (re-enter at the line)", dict(exit_band=.03)),
    ("Exit needs 5% (re-enter at the line)", dict(exit_band=.05)),
    ("Re-entry needs 1% (exit at the line)", dict(entry_band=.01)),
    ("Re-entry needs 1.5% (exit at the line)", dict(entry_band=.015)),
    ("Re-entry needs 2% (exit at the line)", dict(entry_band=.02)),
    ("Re-entry needs 2.5% (exit at the line)", dict(entry_band=.025)),
    ("Re-entry needs 3% (exit at the line)", dict(entry_band=.03)),
    ("Re-entry needs 4% (exit at the line)", dict(entry_band=.04)),
    ("Two month-ends in a row to exit", dict(confirm=2)),
    ("Score must be ≤ −1 (not ≤ 0)", dict(thr=-1.0)),
    ("Score must be ≤ −2 (not ≤ 0)", dict(thr=-2.0)),
    ("200-day only (no score)", dict(use_score=False)),
    ("200-day only, band 2%", dict(use_score=False, exit_band=.02, entry_band=.02)),
    ("200-day only, band 3%", dict(use_score=False, exit_band=.03, entry_band=.03)),
    ("200-day only, re-entry needs 2%", dict(use_score=False, entry_band=.02)),
]
ERAS_PRE = ("1962–89", "1990–2008", "2009–20")


def episodes(p, fn_a, fn_b):
    """Stretches where two plans hold different books, and what B gained over A in each."""
    cfg = lambda fn: Config(weights=dict(bull=ON, cautious=ON, defensive=OFF, crisis=OFF), start=START, infl_cap=0.04, plan_fn=fn)
    ea, ha, _ = run(p, cfg(fn_a))
    eb, hb, _ = run(p, cfg(fn_b))
    ra, rb = np.log1p(ea.pct_change().fillna(0)), np.log1p(eb.pct_change().fillna(0))
    # a day's return is earned by the book held at the previous close (trades happen at the close)
    ha, hb = ha.shift(1).fillna(ha.iloc[0]), hb.shift(1).fillna(hb.iloc[0])
    d = (ha >= 2) != (hb >= 2)
    rows = []
    pos = pd.Series(np.arange(len(d)), index=d.index)
    for _, idx in d.groupby((d != d.shift()).cumsum()):
        if idx.iloc[0]:
            a, b = idx.index[0], idx.index[-1]
            last_month = d.index[max(pos[a], pos[b] - 1)]       # b is the trading day after the month-end switch back
            rows.append((a, last_month, bool(hb.loc[a] >= 2), np.expm1(rb.loc[a:b].sum() - ra.loc[a:b].sum())))
    return rows


def main():
    os.makedirs(OUT, exist_ok=True)
    p = build_panel()
    res = [(name, evaluate(p, grace_plan(**kw))) for name, kw in VARIANTS]
    base = res[0][1]
    worst_pre = {n: min(m[k] - base[k] for k in ERAS_PRE) for n, m in res[1:]}
    ranked = sorted(res[1:], key=lambda r: -worst_pre[r[0]])
    L = ["# More grace around the 200-day?\n",
         f"_Generated by `backtest/grace_study.py` · {START[:4]}–{p.index[-1].year} · data through {p.index[-1].date()}._\n",
         "Monthly rule: at each month-end close, go defensive (40% SPY + 60% Treasuries; T-bills while CPI > 4%) if the S&P is "
         "below its 200-day **and** the score is ≤ 0. Otherwise hold 60% SPY + 40% 3x. The grace variants change what counts "
         "as \"below\".\n",
         "- **Band X%:** checked at month-ends only. The S&P must close X% under the 200-day to flip to below, and X% over it "
         "to flip back. In between, last month's state holds.",
         "- **Exit / re-entry needs X%:** only that side of the move needs the X%.",
         "- **Two month-ends in a row:** two consecutive month-ends must say defensive before the switch.\n",
         "The Δ columns are CAGR change vs the current rule in pts/yr, each era backtested as part of the full run. A data "
         "revision alone moved results by 0.25 pts/yr, so smaller differences are noise.\n",
         "## Bottom line\n",
         f"Current rule: {pct(base['cagr'], 2)}/yr overall, {pct(base['Last 5 yrs'])}/yr over the last 5 years. Almost "
         "every kind of grace helps the last 5 years, because that stretch was full of small crosses of the line. The test "
         "that matters is the eras before it. Variants are ranked by their worst era before 2021 (CAGR change in pts/yr vs "
         "the current rule).\n",
         "| Variant | Worst era before 2021 | Overall | Last 5 yrs |", "|---|---|---|---|"]
    L += [f"| {n} | {pct(worst_pre[n] if abs(worst_pre[n]) >= 0.0005 else 0.0, 1, True)} | {pct(m['cagr'] - base['cagr'], 2, True)} | {pct(m['Last 5 yrs'])} |" for n, m in ranked]
    L += ["\nGrace on the way **back in** (exit at the line, re-enter only once the S&P is 1–2.5% over it) is roughly neutral or "
          "better in every era. Grace on the way **out** (exit bands, symmetric bands, two-month confirmation) costs more in "
          "the earlier eras, mostly by exiting late in real bear markets.\n",
          "## All results\n",
         "| Variant | CAGR | Sharpe | Max DD | 1973–74 | 2000–02 | 2008 | 2020 | 2022 | Δ 1962–89 | Δ 1990–2008 | Δ 2009–20 | Last 5 yrs | Switches/yr | Time defensive |",
         "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for name, m in res:
        L.append(f"| {name} | {pct(m['cagr'], 2)} | {m['sharpe']:.2f} | {pct(m['maxdd'], 0)} | {pct(m['dd_1973-74'], 0)} | "
                 f"{pct(m['dd_2000-02'], 0)} | {pct(m['dd_2008'], 0)} | {pct(m['dd_2020'], 0)} | {pct(m['dd_2022'], 0)} | "
                 f"{pct(m['1962–89'] - base['1962–89'], 1, True)} | {pct(m['1990–2008'] - base['1990–2008'], 1, True)} | "
                 f"{pct(m['2009–20'] - base['2009–20'], 1, True)} | {pct(m['Last 5 yrs'])} | {m['switches']:.1f} | {pct(m['defensive'], 0)} |")
    ep = episodes(p, grace_plan(), grace_plan(entry_band=.02))
    L += ["\n## Re-entry needs 2%: every stretch where it held a different book than the current rule\n",
          f"{len(ep)} stretches in {p.index[-1].year - int(START[:4]) + 1} years; it came out ahead in "
          f"{sum(g > 0 for *_, g in ep)}. In each one, the current rule had re-entered just above the 200-day while the "
          "variant waited.\n",
          "| From | To | Gain vs current rule |", "|---|---|---|"]
    L += [f"| {a:%b %Y} | {b:%b %Y} | {pct(g, 1, True)}% |" for a, b, _, g in ep]
    g22 = sum(np.log1p(g) for a, b, _, g in ep if a.year == 2022)
    L.append(f"\nWithout the two 2022 stretches, the gain works out to about "
             f"{pct(np.expm1((sum(np.log1p(g) for *_, g in ep) - g22) / (p.index[-1].year - int(START[:4]) + 1)), 2)}/yr.")
    # how often does the score change the call vs the plain 200-day rule?
    rule_h, ma_h = base["held"] >= 2, dict(res)["200-day only (no score)"]["held"] >= 2
    me = decision_mask(rule_h.index, "M")
    diff = (rule_h != ma_h)[me]
    L += ["\n## Is the score doing anything beyond the 200-day?\n",
          f"The rule and the plain 200-day rule hold the same book {pct(1 - diff.mean(), 0)} of months. The difference is the "
          f"{pct(diff.mean(), 0)} of months when the S&P is below its 200-day but the score is positive, so the rule stays "
          f"invested. Over the full period that's {pct(base['cagr'] - dict(res)['200-day only (no score)']['cagr'], 2, True)} "
          "pts/yr for the score.\n"]
    open(os.path.join(OUT, "GRACE.md"), "w").write("\n".join(L) + "\n")
    print("\n".join(L))


if __name__ == "__main__":
    sys.exit(main())
