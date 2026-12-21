#!/usr/bin/env python3
"""How much signal is in the score itself, apart from the 200-day gate?

1. Timing rules on the same books (risk-on 60% SPY + 40% 3x; defensive 40% SPY +
   60% Treasuries, T-bills while CPI > 4%), decided at month-ends:
     - the current rule (S&P below its 200-day AND score <= 0)
     - the score alone, with the 200-day only as its +/-1 trend component
     - the score without the trend component (macro + valuation only)
     - the plain 200-day rule, and never switching
2. What the S&P did in the month after each month-end, bucketed by the score.
3. Each of the 8 components: alone, and dropped from the rule.

Needs data/components.csv (node export_signals.js --components).

    python signal_study.py      -> report/SIGNAL.md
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
KEYS = ["trend", "unemp", "vix", "cape", "pie", "alloc", "curve", "fed"]
NAMES = {"trend": "S&P vs 200-day", "unemp": "Unemployment", "vix": "VIX", "cape": "CAPE", "pie": "P/IE",
         "alloc": "Investor equity allocation", "curve": "Yield curve", "fed": "Fed policy"}
SINCE = {"vix": 1990, "curve": 1976}          # first year each component exists in the score
ERAS = {"1962–89": ("1962-02-01", "1989-12-31"), "1990–2008": ("1990-01-01", "2008-12-31"), "2009–26": ("2009-01-01", None)}


def load():
    p = build_panel()
    c = pd.read_csv(os.path.join(HERE, "data", "components.csv"), parse_dates=["date"]).set_index("date")
    c = c.reindex(p.index).ffill()                      # month-end values; only read at month-ends
    return p, c


def rule_plan(defensive):
    """defensive(q, c) -> bool array over q's days; read at month-ends only."""
    def fn(q, cfg):
        me = decision_mask(q.index, "M")
        d = defensive(q, C.loc[q.index])
        out = np.full(len(q), -1, dtype=np.int8)
        out[me] = np.where(d[me], 2, 0)
        return out, (2 if d[0] else 0)
    return fn


def evaluate(p, fn):
    cfg = Config(weights=dict(bull=ON, cautious=ON, defensive=OFF, crisis=OFF), start=START, infl_cap=0.04, plan_fn=fn)
    eq, held, st = run(p, cfg)
    m = metrics(eq, p["ret_cash"])
    yrs = (eq.index[-1] - eq.index[0]).days / 365.25
    m["switches"] = (held >= 2).astype(int).diff().abs().sum() / yrs
    m["defensive"] = float((held >= 2).mean())
    for k, (a, b) in list(ERAS.items()) + [("last5", ("2021-12-20", None))]:
        w = eq.loc[a:b] if b else eq.loc[a:]
        m[k] = (w.iloc[-1] / w.iloc[0]) ** (365.25 / (w.index[-1] - w.index[0]).days) - 1
    return m


def below(q):
    return q["sp"].values < q["ma200"].values


def score_wo(c, drop=()):
    """Composite score with some components removed (missing components count as 0, as in the tool)."""
    return c[[k for k in KEYS if k not in drop]].fillna(0).sum(axis=1).values


def forward(p):
    """For each month-end: S&P return over the next month, realized vol, and worst drawdown over the next 3 months."""
    r = p["ret_spx"].fillna(0)
    idx = np.flatnonzero(decision_mask(p.index, "M"))
    tr = (1 + r).cumprod().values
    rows = []
    for j, i in enumerate(idx[:-1]):
        nxt = idx[j + 1]
        k = min(i + 63, len(tr) - 1)
        path = tr[i:k + 1] / tr[i]
        rows.append((p.index[i], tr[nxt] / tr[i] - 1, r.values[i + 1:nxt + 1].std() * np.sqrt(252),
                     (path / np.maximum.accumulate(path) - 1).min()))
    return pd.DataFrame(rows, columns=["date", "r1", "vol", "dd3"]).set_index("date")


def pct(v, d=1, sign=False):
    return f"{100 * v:+.{d}f}" if sign else f"{100 * v:.{d}f}%"


C = None


def main():
    global C
    os.makedirs(OUT, exist_ok=True)
    p, C = load()
    rules = [
        ("Never switch (always 60% SPY + 40% 3x)", lambda q, c: np.zeros(len(q), bool)),
        ("Plain 200-day (below → defensive)", lambda q, c: below(q)),
        ("**Current rule** (below 200-day and score ≤ 0)", lambda q, c: below(q) & (q["score"].values <= 0)),
    ]
    rules.append(("200-day + unemployment only (below and unemployment rising)",
                  lambda q, c: below(q) & (c["unemp"].fillna(0).values < 0)))
    for t in (-2, -1, 0, 1):
        rules.append((f"Score alone ≤ {t:+d} (200-day only inside the score)", lambda q, c, t=t: q["score"].values <= t))
    for t in (-2, -1, 0, 1):
        rules.append((f"Score without the trend ≤ {t:+d} (no 200-day at all)", lambda q, c, t=t: score_wo(c, ("trend",)) <= t))
    res = [(n, evaluate(p, rule_plan(f))) for n, f in rules]
    cur, ma = res[2][1], res[1][1]
    alone = [(n, m) for n, m in res if n.startswith("Score alone")]
    noma = [(n, m) for n, m in res if n.startswith("Score without")]
    best_alone = max(alone, key=lambda r: r[1]["cagr"])
    best_noma = max(noma, key=lambda r: r[1]["cagr"])

    L = ["# How much signal is in the score itself?\n",
         f"_Generated by `backtest/signal_study.py` · {START[:4]}–{p.index[-1].year} · data through {p.index[-1].date()}._\n",
         "Same books throughout: risk-on 60% SPY + 40% 3x; defensive 40% SPY + 60% Treasuries (T-bills while CPI > 4%). "
         "Decisions are made at month-end closes on lag-aware data. The score sums 8 signals: the S&P vs its 200-day (±1), "
         "unemployment, VIX (from 1990), CAPE (±0.5), P/IE (±0.5), investor equity allocation, the yield curve (from 1976) "
         "and Fed policy.\n",
         "## Bottom line\n",
         f"- **The 200-day does most of the work.** Plain 200-day: {pct(ma['cagr'], 2)}/yr, Sharpe {ma['sharpe']:.2f}. Adding the "
         f"score as a filter (the current rule): {pct(cur['cagr'], 2)}, Sharpe {cur['sharpe']:.2f}.",
         f"- **The score alone is no better than the 200-day, and riskier.** With the 200-day inside the score, its best "
         f"threshold reaches {pct(best_alone[1]['cagr'], 2)}/yr (Sharpe {best_alone[1]['sharpe']:.2f}, max DD {pct(best_alone[1]['maxdd'], 0)}). "
         f"Without the 200-day it reaches {pct(best_noma[1]['cagr'], 2)}/yr (Sharpe {best_noma[1]['sharpe']:.2f}, max DD "
         f"{pct(best_noma[1]['maxdd'], 0)}). Both thresholds were picked after the fact. Never switching: "
         f"{pct(res[0][1]['cagr'], 2)}, Sharpe {res[0][1]['sharpe']:.2f}.",
         "- **The information is at the extremes, and mostly about risk.** See section 2.",
         "- **Within the rule, unemployment is the component that matters.** See section 3.\n",
         "## 1. Timing on the score, with and without the 200-day\n",
         "| Rule | CAGR | Sharpe | Max DD | 1973–74 | 2000–02 | 2008 | 2020 | 2022 | 1962–89 | 1990–2008 | 2009–26 | Last 5 yrs | Defensive | Switches/yr |",
         "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for n, m in res:
        L.append(f"| {n} | {pct(m['cagr'], 2)} | {m['sharpe']:.2f} | {pct(m['maxdd'], 0)} | {pct(m['dd_1973-74'], 0)} | "
                 f"{pct(m['dd_2000-02'], 0)} | {pct(m['dd_2008'], 0)} | {pct(m['dd_2020'], 0)} | {pct(m['dd_2022'], 0)} | "
                 f"{pct(m['1962–89'])} | {pct(m['1990–2008'])} | {pct(m['2009–26'])} | {pct(m['last5'])} | "
                 f"{pct(m['defensive'], 0)} | {m['switches']:.1f} |")

    # 2. what happened next, by score bucket
    fw = forward(p).loc[START:]
    cm = C.loc[fw.index]
    sigs = {"Score (as used)": cm["score"].values, "Score without the trend": score_wo(cm, ("trend",)),
            "Trend alone (S&P vs 200-day)": cm["trend"].values}
    L += ["\n## 2. What the S&P did in the month after each month-end, by signal\n",
          "Per-year figures are next-month returns and volatility, annualized. \"Fell 10%+\" is the share of months followed by "
          "a drop of at least 10% from that close within the next 3 months.\n",
          "| Signal | Reading | Months | Return (per yr) | Volatility | Fell 10%+ within 3 months |", "|---|---|---|---|---|---|"]

    def bucket_rows(name, x, cuts):
        for lab, lo, hi in cuts:
            sel = (x > lo) & (x <= hi)
            if sel.sum() < 12:
                continue
            f = fw[sel]
            L.append(f"| {name} | {lab} | {sel.sum()} | {pct((1 + f.r1.mean()) ** 12 - 1)} | {pct(f.vol.mean(), 0)} | "
                     f"{pct((f.dd3 <= -0.10).mean(), 0)} |")
    bucket_rows("Score (as used)", sigs["Score (as used)"],
                [("≤ −3", -99, -3), ("−2.5 to −1", -3, -1), ("−0.5 to +0.5", -1, 0.5), ("+1 to +2", 0.5, 2), ("≥ +2.5", 2, 99)])
    bucket_rows("Score without the trend", sigs["Score without the trend"],
                [("≤ −2", -99, -2), ("−1.5 to −0.5", -2, -0.5), ("0 to +1", -0.5, 1), ("≥ +1.5", 1, 99)])
    bucket_rows("Trend alone", sigs["Trend alone (S&P vs 200-day)"], [("below (−1)", -99, 0), ("above (+1)", 0, 99)])
    allm = fw
    L.append(f"| All months | | {len(allm)} | {pct((1 + allm.r1.mean()) ** 12 - 1)} | {pct(allm.vol.mean(), 0)} | "
             f"{pct((allm.dd3 <= -0.10).mean(), 0)} |")

    # 3. components: alone, and dropped from the current rule / the score-alone rule
    L += ["\n## 3. Each component\n",
          "**Alone:** defensive whenever that one signal is negative. **Dropped:** the current rule with that signal removed from "
          "the score (the 200-day gate stays). **Next month when negative vs positive:** annualized S&P return and volatility "
          "in the month after the signal read negative vs positive, over the years it exists.\n",
          "| Component | Exists from | Alone: CAGR | Alone: Sharpe | Dropped from rule: CAGR change | Next month when negative | When positive | Vol negative / positive |",
          "|---|---|---|---|---|---|---|---|"]
    for k in KEYS:
        alone = evaluate(p, rule_plan(lambda q, c, k=k: c[k].fillna(0).values < 0))
        if k == "trend":
            drop = evaluate(p, rule_plan(lambda q, c: score_wo(c, ("trend",)) <= 1))     # gate needs below; score w/o trend + (-1) <= 0
            drop_txt = "n/a (it is the gate)"
        else:
            drop = evaluate(p, rule_plan(lambda q, c, k=k: below(q) & (score_wo(c, (k,)) <= 0)))
            drop_txt = pct(drop["cagr"] - cur["cagr"], 2, True)
        x = cm[k].values
        neg, pos = fw[x < 0], fw[x > 0]
        L.append(f"| {NAMES[k]} | {SINCE.get(k, 1962)} | {pct(alone['cagr'], 2)} | {alone['sharpe']:.2f} | {drop_txt} | "
                 f"{pct((1 + neg.r1.mean()) ** 12 - 1) if len(neg) else '—'} | {pct((1 + pos.r1.mean()) ** 12 - 1) if len(pos) else '—'} | "
                 f"{pct(neg.vol.mean(), 0) if len(neg) else '—'} / {pct(pos.vol.mean(), 0) if len(pos) else '—'} |")
    open(os.path.join(OUT, "SIGNAL.md"), "w").write("\n".join(L) + "\n")
    print("\n".join(L))


if __name__ == "__main__":
    sys.exit(main())
