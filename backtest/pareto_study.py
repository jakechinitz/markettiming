#!/usr/bin/env python3
"""The return-versus-drawdown frontier when every part of the strategy can move.

Fixed: month-end checks, next-day trades, the 2% re-entry band, at most 60% in the 3x fund.
Varied together (504 versions):
  risk-on book    3x fund 0-60%, Treasuries 0-40%, the rest SPY
  risk-off book   SPY 0-60%, the rest in the safe asset
  safe asset      Treasuries with T-bills while CPI > 4% / always Treasuries / always T-bills
  signal          200-day + score (the strategy) / 200-day only

Risk is measured on daily closes: the worst drawdown from any day's high to any later day's low, with and
without the October 1987 crash; Sharpe and Sortino from daily returns; and a stress test that holds the
risk-on book through 19 Feb - 23 Mar 2020 with no exit.

    python pareto_study.py      -> report/PARETO.md, report/pareto.png
"""
import os
import itertools
import numpy as np
import pandas as pd
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

from alpha_study import Sim, pct, pts
from signal_study import load, START

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "report")
SPLIT = "1994-01-01"
PRE87, POST87 = "1987-08-25", "1988-01-01"                              # the 1987 crash sits between these
STRESS = ("2020-02-19", "2020-03-23")
X3 = (0, .1, .2, .3, .4, .5, .6)
BOND_ON = (0, .2, .4)
SPY_OFF = (0, .2, .4, .6)
SAFE = {"switch": "Treasuries (T-bills while CPI > 4%)", "tsy": "Treasuries always", "bill": "T-bills always"}
SIGNAL = {True: "200-day + score", False: "200-day only"}
BASE = dict(x3=.4, bond=0, off=.4, safe="switch", score=True)          # the strategy


def main():
    p, _ = load()
    s = Sim(p); q = s.q; dec = s.dec
    rel = (q["sp"] / q["ma200"] - 1).values[dec]; score = q["score"].values[dec]
    bs = np.empty(len(rel), bool); b = rel[0] < 0
    for i, r in enumerate(rel):
        if b and r > .02:
            b = False
        elif not b and r < 0:
            b = True
        bs[i] = b
    cash = pd.Series(s.cash, index=s.idx); hot = s.hot.copy()
    Gs = pd.DataFrame(s.G[1:], index=s.idx).loc[STRESS[0]:STRESS[1]]; Gs = (Gs / Gs.iloc[0]).values
    mdd = lambda w: float((w / w.cummax() - 1).min())

    def stats(eq, w_on):
        r = eq.pct_change().dropna(); ex = r - cash.reindex(r.index); dd = eq / eq.cummax() - 1
        cg = lambda w: (w.iloc[-1] / w.iloc[0]) ** (365.25 / (w.index[-1] - w.index[0]).days) - 1
        path = pd.Series(Gs @ np.asarray(w_on, float))
        return dict(cagr=(eq.iloc[-1] / eq.iloc[0]) ** (252 / len(r)) - 1, sharpe=ex.mean() / r.std() * np.sqrt(252),
                    sortino=ex.mean() * 252 / (np.sqrt((np.minimum(ex, 0) ** 2).mean()) * np.sqrt(252)),
                    dd=dd.min(), ddx=min(mdd(eq.loc[:PRE87]), mdd(eq.loc[POST87:])), ulcer=np.sqrt((dd ** 2).mean()), wday=r.min(),
                    wm=eq.resample("ME").last().pct_change().min(), stress=mdd(path), h1=cg(eq.loc[:SPLIT]), h2=cg(eq.loc[SPLIT:]),
                    y22=eq.loc[:"2022-12-31"].iloc[-1] / eq.loc[:"2021-12-31"].iloc[-1] - 1)

    def run(x3, bond, off, safe, sc):
        d = bs & (score <= 0) if sc else bs
        col = 3 if safe == "bill" else 2
        on = np.zeros(4); on[0], on[1], on[col] = 1 - x3 - bond, x3, bond
        W = np.zeros((len(d), 4)); W[~d] = on
        W[d, 0], W[d, col] = off, 1 - off
        s.hot = hot if safe == "switch" else np.zeros_like(hot)
        eq = pd.Series(s.run(W), index=s.idx); s.hot = hot
        return stats(eq, on)

    rows = []
    for x3, bond, off, safe, sc in itertools.product(X3, BOND_ON, SPY_OFF, SAFE, SIGNAL):
        rows.append(dict(x3=x3, bond=bond, off=off, safe=safe, score=sc, **run(x3, bond, off, safe, sc)))
    df = pd.DataFrame(rows)
    spy = pd.Series(stats(pd.Series(s.G[1:, 0], index=s.idx), (1, 0, 0, 0)))
    key = lambda **k: df[np.logical_and.reduce([df[c] == v for c, v in k.items()])].iloc[0]
    base = key(**BASE)

    def frontier(d, risk, sign=1):                                        # sign +1: larger is better (drawdowns are negative)
        v = d.sort_values("cagr", ascending=False); best = -np.inf; keep = []
        for i, r in v.iterrows():
            if sign * r[risk] > best + 1e-12:
                keep.append(i); best = sign * r[risk]
        return d.loc[keep].sort_values("cagr")
    F, FX = frontier(df, "dd"), frontier(df, "ddx")

    def on_txt(r):
        return " + ".join(t for t in (f"{(1 - r.x3 - r.bond) * 100:.0f}% SPY" if 1 - r.x3 - r.bond > 1e-9 else "", f"{r.x3 * 100:.0f}% 3x" if r.x3 else "",
                                      f"{r.bond * 100:.0f}% {'T-bills' if r.safe == 'bill' else 'Treasuries'}" if r.bond else "") if t)
    def off_txt(r):
        t = " + ".join(t for t in (f"{r.off * 100:.0f}% SPY" if r.off else "", f"{(1 - r.off) * 100:.0f}% {'T-bills' if r.safe == 'bill' else 'Treasuries'}") if t)
        return t + {"switch": " (T-bills while CPI > 4%)", "tsy": " (never T-bills)", "bill": ""}[r.safe]
    HEAD = "CAGR | Sharpe | Sortino | Worst drawdown | …without 1987 | 2020-style crash, no exit | Worst day | 1962–93 | 1994–2026"
    NC = 9
    cells = lambda r: (f"{pct(r.cagr, 2)} | {r.sharpe:.2f} | {r.sortino:.2f} | {pct(r.dd, 0)} | {pct(r.ddx, 0)} | {pct(r.stress, 0)} | {pct(r.wday, 0)} | "
                       f"{pct(r.h1)} | {pct(r.h2)}")

    L = ["# The return-versus-drawdown frontier\n",
         f"_Generated by `backtest/pareto_study.py` · {START[:4]}–{p.index[-1].year} · data through {p.index[-1].date()}._\n",
         f"{len(df)} versions of the strategy, varying the risk-on book (3x fund 0–60%, Treasuries 0–40%, the rest SPY), the risk-off book (SPY 0–60%, the rest safe), "
         "the safe asset, and whether the score is used. Fixed: month-end checks, the 2% re-entry band, at most 60% in the 3x fund.\n",
         "**How risk is measured.** Everything is on daily closes. *Worst drawdown* is the largest fall from any day's high to any later day's low, not a month-end figure. "
         f"*Without 1987* is the same, leaving out {PRE87} to {POST87}. *2020-style crash, no exit* holds the risk-on book from {STRESS[0]} to {STRESS[1]} "
         "(the S&P fell 34% in 23 trading days) as if no month-end had fallen in between. Sharpe and Sortino use daily returns over the whole period, 1987 included. "
         "Intraday lows are not in the data and would be somewhat deeper.\n",
         "![frontier](pareto.png)\n"]
    BL = len(L)

    # ---- 1. the leverage ladder
    L += ["## 1. The leverage ladder: the strategy with more or less 3x\n",
          "| 3x fund in the risk-on book | " + HEAD + " |", "|---|" + "---|" * NC]
    lad = {}
    for x in X3:
        r = key(**{**BASE, "x3": x}); lad[x] = r
        L.append(f"| {'**' if x == BASE['x3'] else ''}{x * 100:.0f}%{' (the strategy)**' if x == BASE['x3'] else ''} | {cells(r)} |")
    L.append(f"| _Hold SPY_ | {cells(spy)} |")

    # ---- 2. best version per drawdown budget
    def budget_table(col, budgets, title, note):
        out = {}; last = None
        L.extend([f"\n## {title}\n", note + "\n", "| Budget | Risk-on book | Risk-off book | Signal | " + HEAD + " |", "|---|---|---|---|" + "---|" * NC])
        for bud in budgets:
            ok = df[df[col] >= -bud - 1e-9]
            if ok.empty:
                continue
            r = ok.sort_values("cagr").iloc[-1]; out[bud] = r
            if last is not None and r.name == last:
                continue
            last = r.name
            L.append(f"| {pct(-bud, 0)} | {on_txt(r)} | {off_txt(r)} | {SIGNAL[r.score]} | {cells(r)} |")
        return out
    BD = budget_table("dd", (.35, .40, .45, .50, .55, .60, .66), "2. The highest return for each worst-drawdown budget, 1987 included", "The budget is the deepest fall from any daily high you accept.")
    BX = budget_table("ddx", (.25, .30, .35, .40, .45, .50), "3. The same, leaving out the 1987 crash", "Same budgets applied to the worst drawdown outside the 1987 crash. The other columns still include 1987.")

    # ---- 4. best by Sharpe and Sortino
    L += ["\n## 4. The best versions by Sharpe and by Sortino\n", "| | Risk-on book | Risk-off book | Signal | " + HEAD + " |", "|---|---|---|---|" + "---|" * NC]
    bsh, bso = df.sort_values("sharpe").iloc[-1], df.sort_values("sortino").iloc[-1]
    lev_ok = df[df.x3 >= .2]
    lsh, lso = lev_ok.sort_values("sharpe").iloc[-1], lev_ok.sort_values("sortino").iloc[-1]
    for lab, r in (("Highest Sharpe", bsh), ("Highest Sortino", bso), ("Highest Sharpe with 20%+ in 3x", lsh), ("Highest Sortino with 20%+ in 3x", lso), ("**The strategy**", base)):
        L.append(f"| {lab} | {on_txt(r)} | {off_txt(r)} | {SIGNAL[r.score]} | {cells(r)} |")
    L += [f"| _Hold SPY_ | 100% SPY | — | none | {cells(spy)} |"]

    # ---- 5. one lever at a time
    L += ["\n## 5. What each lever does, one at a time from the strategy\n",
          "Each row changes one setting and leaves the rest as the strategy has them. The last two columns show whether the change helped in each half of the history.\n",
          "| Change | CAGR | Sharpe | Sortino | Worst drawdown | …without 1987 | 2022 | Change in CAGR: 1962–93 | 1994–2026 |", "|---|---|---|---|---|---|---|---|---|",
          f"| **The strategy** | {pct(base.cagr, 2)} | {base.sharpe:.2f} | {base.sortino:.2f} | {pct(base.dd, 0)} | {pct(base.ddx, 0)} | {pct(base.y22, 0)} | — | — |"]
    lever = {}
    def lev(label, tag, **chg):
        r = key(**{**BASE, **chg}); lever[tag] = r
        L.append(f"| {label} | {pct(r.cagr, 2)} | {r.sharpe:.2f} | {r.sortino:.2f} | {pct(r.dd, 0)} | {pct(r.ddx, 0)} | {pct(r.y22, 0)} | {pts(r.h1 - base.h1)} | {pts(r.h2 - base.h2)} |")
    for o in (0, .2, .6):
        lev(f"{o * 100:.0f}% SPY in the risk-off book (not 40%)", f"o{o:g}", off=o)
    lev("Safe asset: Treasuries always", "tsy", safe="tsy"); lev("Safe asset: T-bills always", "bill", safe="bill")
    lev("20% Treasuries in the risk-on book (in place of SPY)", "b2", bond=.2); lev("40% Treasuries in the risk-on book", "b4", bond=.4)
    lev("No score (200-day only)", "ns", score=False)

    # ---- chart: two panels, same y axis
    fig, axes = plt.subplots(1, 2, figsize=(11, 5.2), dpi=160, sharey=True)
    for ax, col, fr, title in ((axes[0], "dd", F, "Worst drawdown at any point"), (axes[1], "ddx", FX, "Worst drawdown, leaving out the 1987 crash")):
        ax.scatter(-df[col] * 100, df.cagr * 100, s=9, color="#c9c9c9", linewidths=0, label=f"All {len(df)} versions", zorder=2)
        ax.plot(-fr[col] * 100, fr.cagr * 100, color="#257de0", lw=2, marker="o", ms=4, mec="white", mew=1, label="Frontier", zorder=3)
        ax.scatter([-base[col] * 100], [base.cagr * 100], s=90, color="#f47230", edgecolors="white", linewidths=2, label="The strategy", zorder=5)
        ax.scatter([-spy[col] * 100], [spy.cagr * 100], s=90, color="#666666", edgecolors="white", linewidths=2, label="Hold SPY", zorder=5)
        ax.annotate("The strategy", (-base[col] * 100, base.cagr * 100), xytext=(22, -52), textcoords="offset points", fontsize=9, color="#191919",
                    arrowprops=dict(arrowstyle="-", color="#666666", lw=0.8, shrinkB=6))
        ax.annotate("Hold SPY", (-spy[col] * 100, spy.cagr * 100), xytext=(8, -4), textcoords="offset points", fontsize=9, color="#191919")
        ax.set_title(title, loc="left", fontsize=10.5, color="#191919"); ax.set_xlabel("Drawdown (%)", color="#666666")
        ax.grid(color="#ececec", lw=0.8, zorder=0); ax.tick_params(colors="#666666", labelsize=9); ax.set_xlim(8, 70)
        for sp_ in ax.spines.values():
            sp_.set_visible(False)
    axes[0].set_ylabel("Return per year (%)", color="#666666"); axes[1].legend(frameon=False, fontsize=9, loc="lower right")
    fig.tight_layout(); os.makedirs(OUT, exist_ok=True); fig.savefig(os.path.join(OUT, "pareto.png"), facecolor="white"); plt.close(fig)

    # ---- bottom line
    top = lad[X3[-1]]; un = lad[0]; o0, ns, tsy = lever["o0"], lever["ns"], lever["tsy"]
    dom = df[(df.cagr > base.cagr + 1e-9) & (df.dd >= base.dd - 1e-9)]
    L[BL:BL] = [
        "## Bottom line\n",
        f"- **Drawdowns here are already the worst at any point on daily closes.** The strategy: {pct(base.dd, 0)} at its worst, which is the 1987 crash; {pct(base.ddx, 0)} at its worst "
        f"outside it. SPY: {pct(spy.dd, 0)} and {pct(spy.ddx, 0)}.",
        f"- **Leaving out 1987, the worst drawdown stays {'shallower than' if all(lad[x].ddx > spy.ddx for x in X3) else 'close to'} SPY's all the way up to the 60% cap.** 60% in 3x: {pct(top.cagr, 2)}/yr with a worst drawdown outside 1987 of {pct(top.ddx, 0)}. "
        f"The strategy (40%): {pct(base.cagr, 2)} and {pct(base.ddx, 0)}. No 3x: {pct(un.cagr, 2)} and {pct(un.ddx, 0)}.",
        f"- **1987 is not the only way to get there.** Holding the strategy's risk-on book through the 2020 crash with no month-end in between loses {pct(-base.stress, 0)}; "
        f"with 60% in 3x, {pct(-top.stress, 0)}; with 20%, {pct(-lad[.2].stress, 0)}. The strategy's actual 2020 loss was smaller only because a month-end fell nine days into the fall.",
        f"- **Sharpe and Sortino barely move with leverage.** No 3x: Sharpe {un.sharpe:.2f}, Sortino {un.sortino:.2f}. The strategy: {base.sharpe:.2f} and {base.sortino:.2f}. "
        f"60% in 3x: {top.sharpe:.2f} and {top.sortino:.2f}. SPY: {spy.sharpe:.2f} and {spy.sortino:.2f}. Leverage scales return and risk together; the timing rule is what lifts both ratios over SPY.",
        f"- **The highest Sharpe ({bsh.sharpe:.2f}) and Sortino ({bso.sortino:.2f}) come with a low return:** {on_txt(bsh)} when on, {off_txt(bsh)} when off, {pct(bsh.cagr, 2)}/yr. "
        f"With 20% or more in 3x the best are {lsh.sharpe:.2f} and {lso.sortino:.2f} at {pct(lsh.cagr, 2)}/yr ({on_txt(lsh)}).",
        f"- **Less SPY in the risk-off book improves Sharpe and Sortino.** From 40% SPY to none: Sharpe {o0.sharpe:.2f} against {base.sharpe:.2f}, Sortino {o0.sortino:.2f} against {base.sortino:.2f}, "
        f"{pts(o0.cagr - base.cagr)} pts/yr ({pts(o0.h1 - base.h1)} in 1962–93, {pts(o0.h2 - base.h2)} in 1994–2026).",
        f"- **The score adds return at the same Sharpe and Sortino, with deeper drawdowns.** Without it: {pct(ns.cagr, 2)}/yr, Sharpe {ns.sharpe:.2f}, Sortino {ns.sortino:.2f}, "
        f"worst drawdown {pct(ns.dd, 0)} ({pct(ns.ddx, 0)} outside 1987).",
        f"- **The strategy is within {abs(BD[.55].cagr - base.cagr) * 100:.1f} points of the frontier.** {len(dom)} of {len(df)} versions beat it on both return and worst drawdown"
        + (", all by holding Treasuries even while CPI is above 4%" if len(dom) and (dom.safe == "tsy").all() else "") + f", which made 2022 {pct(tsy.y22, 0)} instead of {pct(base.y22, 0)}.",
        f"- **These are the best of {len(df)} versions picked after the fact.** Gaps of a few tenths of a point between neighbours are noise.\n"]

    with open(os.path.join(OUT, "PARETO.md"), "w") as fh:
        fh.write("\n".join(L) + "\n")
    print("\n".join(L))


if __name__ == "__main__":
    main()
