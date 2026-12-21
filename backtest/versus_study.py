#!/usr/bin/env python3
"""Rule D vs rule B: what does the score add, judged on more than CAGR and Sharpe?

    B: 60% SPY + 40% 3x; defensive (40% SPY + 60% Treasuries) from a month-end close below the 200-day
       until a month-end close more than 2% above it.
    D: the same, but below the 200-day it stays levered while the dashboard score is above 0.

1. Scorecard: return, downside risk (Sortino, downside deviation, ulcer index, time under water, worst
   stretches), and B with a slightly larger risk-on book so its average exposure equals D's.
2. Head to head over rolling windows and calendar years.
3. Every stretch where the two rules held different books.
4. Every bear market: the score at the peak, when each rule got out, and what each made.
5. Acting faster on a 200-day break when the score is already bad.

    python versus_study.py      -> report/VERSUS.md
"""
import os
import numpy as np
import pandas as pd

from alpha_study import Sim, book, pct, pts, mag, FLOOR, relabel
from signal_study import load, KEYS, START
from engine import Config, run, metrics, decision_mask

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "report")
ON, OFF = (.6, .4, 0, 0), (.4, 0, .6, 0)
BEARS = [("1966", "1966-01-01", "1966-12-31"), ("1968–70", "1968-10-01", "1970-07-31"), ("1973–74", "1972-12-01", "1974-12-31"),
         ("1980–82", "1980-10-01", "1982-09-30"), ("1987", "1987-07-01", "1987-12-31"), ("1990", "1990-06-01", "1990-11-30"),
         ("1998", "1998-06-01", "1998-10-31"), ("2000–02", "2000-01-01", "2002-12-31"), ("2007–09", "2007-07-01", "2009-04-30"),
         ("2011", "2011-04-01", "2011-11-30"), ("2018", "2018-08-01", "2019-01-31"), ("2020", "2020-01-15", "2020-04-30"),
         ("2022", "2021-12-01", "2022-12-31")]


def fast_exit_plan(check=None, eb=0.0, thr=None, band=.02):
    """Rule D on the engine; optionally leave between month-ends on `check` days (W or D) when the S&P is more
    than `eb` below its 200-day and (thr is None or the score is <= thr). Re-entry stays a month-end decision."""
    def fn(q, cfg):
        me = decision_mask(q.index, "M")
        ck = decision_mask(q.index, check) if check else np.zeros(len(q), bool)
        sp, ma, sc = q["sp"].values, q["ma200"].values, q["score"].values
        below = sp[0] < ma[0]; cur = 2 if (below and sc[0] <= 0) else 0
        res = np.full(len(q), -1, dtype=np.int8); reg0 = cur
        for i in range(len(q)):
            rel = sp[i] / ma[i] - 1
            if me[i]:
                if below and rel > band:
                    below = False
                elif not below and rel < 0:
                    below = True
                cur = 2 if (below and sc[i] <= 0) else 0
                res[i] = cur
            elif ck[i] and cur == 0 and rel < -eb and (thr is None or sc[i] <= thr):
                below = True
                if sc[i] <= 0:
                    cur = 2; res[i] = 2
        return res, reg0
    return fn


def main():
    p, c = load()
    s = Sim(p); q = s.q; dec = s.dec; idx = s.idx[dec]
    rel = (q["sp"] / q["ma200"] - 1).values[dec]
    score = q["score"].values[dec]
    x = c.loc[s.idx].iloc[dec][[k for k in KEYS if k != "trend"]].fillna(0).sum(axis=1).values      # score without the 200-day
    cash = pd.Series(s.cash, index=s.idx)
    cash_cagr = (1 + cash).prod() ** (252 / len(cash)) - 1

    def below_state(band):
        out = np.empty(len(rel), bool); b = rel[0] < 0
        for i, r in enumerate(rel):
            if b and r > band:
                b = False
            elif not b and r < 0:
                b = True
            out[i] = b
        return out

    bs = below_state(.02)
    E = {"SPY": np.full(len(dec), 1.0), "B": np.where(bs, FLOOR, 1.8), "D": np.where(bs & (score <= 0), FLOOR, 1.8)}
    on_match = (E["D"].mean() - FLOOR * bs.mean()) / (1 - bs.mean())              # B's risk-on size that gives D's average exposure
    E["Bx"] = np.where(bs, FLOOR, on_match)
    EQ = {k: pd.Series(s.run(book(v)), index=s.idx) for k, v in E.items()}

    def M(e):
        r = e.pct_change().dropna(); ex = r - cash.reindex(r.index)
        dd = e / e.cummax() - 1
        me = e.resample("ME").last(); mr = me.pct_change().dropna()
        uw = (dd < 0).astype(int)
        down = np.sqrt((np.minimum(ex, 0) ** 2).mean()) * np.sqrt(252)
        m = dict(cagr=(e.iloc[-1] / e.iloc[0]) ** (252 / len(r)) - 1, final=e.iloc[-1] / e.iloc[0], vol=r.std() * np.sqrt(252),
                 down=down, maxdd=dd.min(), ulcer=np.sqrt((dd ** 2).mean()), uw10=(dd < -.1).mean(), uw20=(dd < -.2).mean(),
                 uw30=(dd < -.3).mean(), longest=uw.groupby((uw != uw.shift()).cumsum()).cumsum().max() / 252,
                 worst_m=mr.min(), cvar=mr[mr <= mr.quantile(.05)].mean(), sharpe=ex.mean() / r.std() * np.sqrt(252),
                 sortino=ex.mean() * 252 / down)
        m["calmar"] = m["cagr"] / -m["maxdd"]; m["martin"] = (m["cagr"] - cash_cagr) / m["ulcer"]
        for n in (1, 3, 5, 10):
            rr = ((me / me.shift(12 * n)) ** (1 / n) - 1).dropna()
            m[f"worst{n}"] = rr.min(); m[f"p10_{n}"] = rr.quantile(.1); m[f"neg{n}"] = (rr < 0).mean()
        return m
    R = {k: M(e) for k, e in EQ.items()}
    B, D, Bx, SP = R["B"], R["D"], R["Bx"], R["SPY"]

    cols = [("SPY", "SPY"), ("B", "B"), ("D", "D"), ("Bx", f"B with {on_match:.2f}x risk-on (D's average exposure)")]
    rows = [("**Return**", None, None),
            ("CAGR", "cagr", lambda v: pct(v, 2)), ("$1 becomes", "final", lambda v: f"${v:,.0f}"), ("Average exposure", None, None),
            ("**Risk**", None, None),
            ("Volatility", "vol", pct), ("Downside deviation", "down", pct), ("Max drawdown", "maxdd", lambda v: pct(v, 0)),
            ("Ulcer index (depth × length of drawdowns)", "ulcer", pct), ("Time more than 10% under the high", "uw10", lambda v: pct(v, 0)),
            ("Time more than 20% under", "uw20", lambda v: pct(v, 0)), ("Time more than 30% under", "uw30", lambda v: pct(v, 0)),
            ("Longest stretch under the high (years)", "longest", lambda v: f"{v:.1f}"), ("Worst month", "worst_m", lambda v: pct(v, 0)),
            ("Average of the worst 5% of months", "cvar", pct),
            ("**Return per unit of risk**", None, None),
            ("Sharpe (per unit of volatility)", "sharpe", lambda v: f"{v:.2f}"), ("Sortino (per unit of downside)", "sortino", lambda v: f"{v:.2f}"),
            ("Calmar (CAGR ÷ max drawdown)", "calmar", lambda v: f"{v:.2f}"), ("Martin (excess CAGR ÷ ulcer index)", "martin", lambda v: f"{v:.2f}"),
            ("**Bad stretches**", None, None)]
    for n in (1, 3, 5, 10):
        rows += [(f"Worst {n}-year stretch (per year)", f"worst{n}", pct), (f"1-in-10 bad {n}-year stretch", f"p10_{n}", pct),
                 (f"{n}-year stretches that lost money", f"neg{n}", lambda v: pct(v, 0))]

    L = ["# Rule D vs rule B: what the score adds\n",
         f"_Generated by `backtest/versus_study.py` · {START[:4]}–{p.index[-1].year} · data through {p.index[-1].date()}._\n",
         "**B**: 60% SPY + 40% 3x; defensive (40% SPY + 60% Treasuries) from a month-end close below the 200-day until a month-end close "
         "more than 2% above it. **D**: the same, except that below the 200-day it stays levered while the dashboard score is above 0. "
         "The score is the only difference.\n"]
    BL = len(L)
    L += ["## 1. Scorecard\n", "| | " + " | ".join(h for _, h in cols) + " |", "|---|" + "---|" * len(cols)]
    for label, key, fmt in rows:
        if key is None and label != "Average exposure":
            L.append(f"| {label} |" + " |" * len(cols))
        elif label == "Average exposure":
            L.append(f"| {label} | " + " | ".join(f"{E[k].mean():.2f}x" for k, _ in cols) + " |")
        else:
            L.append(f"| {label} | " + " | ".join(fmt(R[k][key]) for k, _ in cols) + " |")

    # ---- head to head
    meD, meB = EQ["D"].resample("ME").last(), EQ["B"].resample("ME").last()
    L += ["\n## 2. Head to head\n", "| Window | D ahead | Same | B ahead | Biggest D lead (per year) | Biggest B lead |", "|---|---|---|---|---|---|"]
    h2h = {}
    for n in (1, 3, 5, 10, 20):
        d = ((meD / meD.shift(12 * n)) ** (1 / n) - (meB / meB.shift(12 * n)) ** (1 / n)).dropna()
        h2h[n] = ((d > 1e-6).mean(), (d < -1e-6).mean())
        L.append(f"| Every {n}-year stretch | {pct((d > 1e-6).mean(), 0)} | {pct((d.abs() <= 1e-6).mean(), 0)} | {pct((d < -1e-6).mean(), 0)} | {pts(d.max(), 1)} | {pts(-d.min(), 1)} |")
    dy = (EQ["D"].resample("YE").last().pct_change() - EQ["B"].resample("YE").last().pct_change()).dropna()
    L.append(f"| Calendar years ({len(dy)}) | {(dy > .001).sum()} | {(dy.abs() <= .001).sum()} | {(dy < -.001).sum()} | {pts(dy.max(), 0)} ({dy.idxmax().year}) | {pts(-dy.min(), 0)} ({dy.idxmin().year}) |")
    ld = (np.log(meD).diff() - np.log(meB).diff()).dropna()
    tstat = ld.mean() / ld.std() * np.sqrt(len(ld))
    L += ["", f"Month by month, D's edge averages {pts(ld.mean() * 12)} pts/yr with a t-statistic of {tstat:.1f} (2 is the usual bar). "
          f"The two rules held different books in {(E['D'] != E['B']).sum()} of {len(dec)} months.\n"]

    # ---- episodes
    dif = E["D"] != E["B"]; eps = []; i = 0
    while i < len(dif):
        if dif[i]:
            j = i
            while j + 1 < len(dif) and dif[j + 1]:
                j += 1
            a = dec[i] + 1; b = dec[j + 1] + 1 if j + 1 < len(dec) else s.n - 1
            g = lambda k: EQ[k].iloc[b] / EQ[k].iloc[a] - 1
            eps.append(dict(start=idx[i], months=j - i + 1, score=score[i], rel=rel[i], spx=g("SPY"), D=g("D"), B=g("B")))
            i = j + 1
        else:
            i += 1
    ep = pd.DataFrame(eps); ep["d"] = ep["D"] - ep["B"]
    L += ["## 3. Every stretch where the score kept D levered while B was defensive\n",
          "| Decided at | Months | Score | S&P vs 200-day | S&P | D | B | D − B |", "|---|---|---|---|---|---|---|---|"]
    for _, r in ep.iterrows():
        L.append(f"| {r['start'].strftime('%b %Y')} | {r['months']} | {r['score']:+.1f} | {pts(r['rel'], 1)}% | {pct(r['spx'])} | {pct(r['D'])} | {pct(r['B'])} | {pts(r['d'], 1)} |")
    wins, losses = ep[ep["d"] > 0], ep[ep["d"] <= 0]
    L += ["", f"{len(ep)} stretches, {int(ep['months'].sum())} months. D ahead in {len(wins)} (average {pts(wins['d'].mean(), 1)} pts), behind in {len(losses)} "
          f"(average {pts(losses['d'].mean(), 1)} pts). The last one was in {ep['start'].iloc[-1].year}.\n"]

    # ---- bear markets
    spx = EQ["SPY"]
    L += ["## 4. Every bear market\n",
          "\"Score at the peak\" is the reading at the last month-end before the S&P's high; \"without the 200-day\" is the other seven signals. "
          "\"Out\" is the first month-end each rule turned defensive, with the S&P's loss from its high by then.\n",
          "| Bear market | S&P peak → trough | Score at the peak | …without the 200-day | Lowest during | B out | D out | Peak → trough: B | D | Peak → 12 months after the trough: S&P | B | D |",
          "|---|---|---|---|---|---|---|---|---|---|---|---|"]
    bears = []
    for name, a, b in BEARS:
        w = spx.loc[a:b]; pk = w.idxmax(); tr = w.loc[pk:].idxmin()
        k0 = np.searchsorted(idx, pk, side="right") - 1
        ks = [k for k in range(k0, len(idx)) if idx[k] <= tr]

        def first(key):
            for k in ks[1:] + [ks[-1] + 1]:
                if k < len(idx) and E[key][k] < 1:
                    return f"{idx[k].strftime('%b %Y')} ({pct(spx.loc[:idx[k]].iloc[-1] / spx.loc[pk] - 1, 0)})"
            return "stayed levered"
        g = lambda key, t1: EQ[key].loc[:t1].iloc[-1] / EQ[key].loc[:pk].iloc[-1] - 1
        t12 = tr + pd.DateOffset(months=12)
        r = dict(name=name, x=x[k0], B=g("B", tr), D=g("D", tr), B12=g("B", t12), D12=g("D", t12))
        bears.append(r)
        L.append(f"| {name} | {pk.strftime('%b %Y')} → {tr.strftime('%b %Y')}: {pct(g('SPY', tr), 0)} | {score[k0]:+.1f} | {x[k0]:+.1f} | {score[ks].min():+.1f} | "
                 f"{first('B')} | {first('D')} | {pct(r['B'], 0)} | {pct(r['D'], 0)} | {pct(g('SPY', t12), 0)} | {pct(r['B12'], 0)} | {pct(r['D12'], 0)} |")
    bf = pd.DataFrame(bears)
    neg_pk = int((bf["x"] <= -1).sum())
    d_worse, d_better = int((bf["D"] < bf["B"] - .005).sum()), int((bf["D"] > bf["B"] + .005).sum())
    L += ["", f"The score without the 200-day was −1 or lower at the peak of {neg_pk} of {len(bf)} bear markets; it is −1 or lower in {pct((x <= -1).mean(), 0)} of all months. "
          f"Peak to trough, D lost more than B in {d_worse}, less in {d_better}, the same in {len(bf) - d_worse - d_better}.\n"]

    # ---- faster exits when the score is bad (engine, daily data)
    def eng(fn):
        eq, _, _ = run(p, Config(weights=dict(bull=ON, cautious=ON, defensive=OFF, crisis=OFF), start=START, infl_cap=0.04, plan_fn=fn))
        m = metrics(eq, p["ret_cash"]); return m
    base = eng(fast_exit_plan())
    assert abs(base["cagr"] - D["cagr"]) < 1e-9, "engine and fast simulator disagree on rule D"
    L += ["## 5. Acting faster when the score is already bad\n",
          "If the score tells real breaks from false ones, leaving as soon as the S&P falls through the 200-day while the score is bad "
          "(instead of waiting for the month-end) should help. Re-entry stays a month-end decision.\n",
          "| Leave between month-ends when… | CAGR | Sharpe | Max DD | 2008 | 2022 |", "|---|---|---|---|---|---|",
          f"| Never (rule D) | {pct(base['cagr'], 2)} | {base['sharpe']:.2f} | {pct(base['maxdd'], 0)} | {pct(base['dd_2008'], 0)} | {pct(base['dd_2022'], 0)} |"]
    fx = []
    for check, cl in (("W", "a week ends"), ("D", "any day closes")):
        for eb in (.0, .02):
            for thr in (None, -1, -2):
                m = eng(fast_exit_plan(check, eb, thr)); fx.append(m["cagr"])
                cond = "score ≤ 0" if thr is None else f"score ≤ {thr}".replace("-", "−")
                L.append(f"| {cl} {'below' if eb == 0 else f'more than {eb * 100:.0f}% below'} the 200-day, {cond} | {pct(m['cagr'], 2)} | {m['sharpe']:.2f} | "
                         f"{pct(m['maxdd'], 0)} | {pct(m['dd_2008'], 0)} | {pct(m['dd_2022'], 0)} |")

    L[BL:BL] = [
        "## Bottom line\n",
        f"- **D makes more; per unit of risk the two are the same.** D {pct(D['cagr'], 2)}/yr against B {pct(B['cagr'], 2)}. Sharpe {D['sharpe']:.2f} and {B['sharpe']:.2f}, "
        f"Sortino {D['sortino']:.2f} and {B['sortino']:.2f}. D is levered more of the time (average exposure {E['D'].mean():.2f}x against {E['B'].mean():.2f}x).",
        f"- **D's drawdowns are deeper and longer.** Ulcer index {pct(D['ulcer'])} against {pct(B['ulcer'])}; more than 20% under its high {pct(D['uw20'], 0)} of the time against "
        f"{pct(B['uw20'], 0)}; worst 12 months {pct(D['worst1'], 0)} against {pct(B['worst1'], 0)}. On drawdown-based ratios B is ahead (Martin {B['martin']:.2f} against {D['martin']:.2f}).",
        f"- **Over long stretches D is usually ahead.** D led in {pct(h2h[10][0], 0)} of 10-year stretches and {pct(h2h[20][0], 0)} of 20-year stretches; its worst 10 years were "
        f"{pct(D['worst10'])}/yr against {pct(B['worst10'])}.",
        f"- **The extra return is what a little more leverage on B would also buy.** B with a {on_match:.2f}x risk-on book (D's average exposure): {pct(Bx['cagr'], 2)}/yr, "
        f"max DD {pct(Bx['maxdd'], 0)}, ulcer {pct(Bx['ulcer'])}, Sortino {Bx['sortino']:.2f}. D: {pct(D['cagr'], 2)}, {pct(D['maxdd'], 0)}, {pct(D['ulcer'])}, {D['sortino']:.2f}.",
        f"- **Where the score earns it: dips below the 200-day that were not bear markets.** In {len(ep)} stretches the score kept D levered while B stepped aside; "
        f"D came out ahead in {len(wins)} (average {pts(wins['d'].mean(), 1)} pts) and behind in {len(losses)} (average {pts(losses['d'].mean(), 1)}). "
        f"Month by month the edge is {pts(ld.mean() * 12)} pts/yr with t = {tstat:.1f}: the history is too short to tell it from zero, in either direction.",
        f"- **In bear markets the score did not help.** Peak to trough, D lost more than B in {d_worse} of {len(bf)}, less in {d_better}. Both rules need the 200-day to break "
        f"before they move, and when the score is bad they leave on the same day. The score without the 200-day was already −1 or lower at {neg_pk} of {len(bf)} peaks, "
        f"but it sits there {pct((x <= -1).mean(), 0)} of the time, and acting on it before the 200-day breaks lost money (report/ALPHA.md).",
        f"- **Leaving faster when the score is bad did not help:** {pct(min(fx), 2)} to {pct(max(fx), 2)}/yr across {len(fx)} versions, against {pct(base['cagr'], 2)} for D.",
        f"- **The score has not changed anything since {ep['start'].iloc[-1].year}.** At every month-end below the 200-day since then the score was 0 or lower, so D and B have held "
        "the same book. Valuation and investor allocation have been negative in most months since 2000 (report/SIGNAL.md), which makes a score above 0 rare.\n"]

    os.makedirs(OUT, exist_ok=True)
    with open(os.path.join(OUT, "VERSUS.md"), "w") as fh:
        fh.write(relabel("\n".join(L), {'D': 'the strategy', 'B': 'the 200-day rule'}) + "\n")
    print("\n".join(L))


if __name__ == "__main__":
    main()
