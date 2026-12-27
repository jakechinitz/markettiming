#!/usr/bin/env python3
"""Is there alpha in the score itself, beyond the 200-day, and how should leverage use it?

1. What the score predicts: next-month S&P return and volatility, for the whole score and its parts.
2. The 200-day crossed with the rest of the score: where does the rest of the score matter?
3. In or de-grossed SPY, no leverage: 100% SPY vs 40% SPY + 60% Treasuries on many score rules,
   each compared with holding the same average exposure and with "shifted-history" placebos
   (the same signal slid forward in time, so it keeps its own behaviour but loses its timing).
4. Ways to use leverage (never more than 60% in the 3x fund): size of the risk-on book, the score
   as a leverage dial, regime tiers, score-only tiers, proportional sizing, 3x + Treasuries.
5. An inflation component in the score (CPI YoY: >3% -1, 2-3% 0, 1-2% +1, 0-1% -0.5, <0 -1),
   on the real CPI release calendar and on the older 2-month lag.
6. Choosing settings on one half of history and testing them on the other.

Needs data/components.csv (node export_signals.js --components).

    python alpha_study.py      -> report/ALPHA.md      (about 3 minutes)
"""
import os
import re
import numpy as np
import pandas as pd

from market import lev_returns
from engine import Config, run, metrics, decision_mask
from signal_study import load, KEYS, START

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "report")
ERAS = [("1962–89", "1962-02-01", "1989-12-31"), ("1990–2008", "1990-01-01", "2008-12-31"), ("2009–26", "2009-01-01", None),
        ("Last 5 yrs", "2021-12-20", None)]
HALVES = [("1962–93", "1962-02-01", "1993-12-31"), ("1994–2026", "1994-01-01", None)]
COL = {k: i for i, k in enumerate(KEYS + ["infl"])}      # columns of the month-end component matrix
FLOOR = 0.4                                               # defensive book: 40% SPY + 60% Treasuries


def relabel(text, names):
    """The studies are written with one-letter working labels; the reports name the rules instead.
    names: {"D": "the strategy", ...}. A name is capitalised at the start of a line, table cell, bold run or sentence."""
    def sub(name):
        def f(m):
            pre = m.string[:m.start()]
            first = re.search(r"(^|\n|\|\s*|\*\*\s*|\.\s+|^-\s+|\n-\s+|#\s+)$", pre)
            return name[0].upper() + name[1:] if first else name
        return f
    for letter, name in names.items():
        text = re.sub(rf"\b[Rr]ule {letter}\b", sub(name), text)
        text = re.sub(rf"(?<![\w'’])\b{letter}\b(?![\w→])(?!\.\*\*)", sub(name), text)
        text = re.sub(rf"\*\*{letter}\.\*\*", "**" + name[0].upper() + name[1:] + ".**", text)
        text = re.sub(rf"(?<=→){letter}\b", name, text)
    return text


def pct(x, d=1):
    return "n/a" if x is None or not np.isfinite(x) else f"{x * 100:.{d}f}%"


def pts(x, d=2):
    return f"{x * 100:+.{d}f}".replace("-", "−")


def mag(x, d=1):
    return f"{abs(x) * 100:.{d}f}"


def num(t):
    return f"{t:g}".replace("-", "−")


class Sim:
    """Month-end decisions, traded at the next close, 5 bp per unit of turnover — the engine's mechanics
    for any month-by-month weight vector (SPY, 3x, Treasuries, T-bills). Checked against the engine in main()."""

    def __init__(self, p, start=START, cost_bps=5.0):
        q = p.loc[start:]
        self.q, self.idx, self.n = q, q.index, len(q)
        R = np.column_stack([q["ret_spx"].values, lev_returns(q, 3.0).values, q["ret_bond"].values, q["ret_cash"].values])
        self.R = np.nan_to_num(R, nan=0.0)
        self.G = np.vstack([np.ones(4), np.cumprod(1 + self.R, axis=0)])     # G[i+1] = growth through day i
        self.dec = np.flatnonzero(decision_mask(q.index, "M"))
        self.hot = q["infl"].fillna(0).values > 0.04                         # T-bills instead of Treasuries
        self.cost = cost_bps / 1e4
        self.cash = q["ret_cash"].fillna(0).values

    def run(self, W):
        W = np.array(W, dtype=float)
        h = self.hot[self.dec]
        W[h, 3] += W[h, 2]; W[h, 2] = 0
        G, eq = self.G, np.empty(self.n)
        hold, prev = W[0].copy(), 0
        for k, d in enumerate(self.dec):
            t = d + 1
            seg = hold * G[prev + 1:t + 2] / G[prev]
            eq[prev:t + 1] = seg.sum(1)
            vals = seg[-1]; assets = vals.sum()
            new = assets * W[k]
            hold = new * (1 - np.abs(new - vals).sum() / assets * self.cost)
            eq[t] = hold.sum(); prev = t + 1
        eq[prev:] = (hold * G[prev + 1:] / G[prev]).sum(1)
        return eq


def book(E):
    """Exposure to the S&P -> weights. Up to 1x: SPY + Treasuries. Above 1x: SPY + 3x, fully invested
    (1.8x = 60% SPY + 40% 3x; 2.2x = 40% SPY + 60% 3x, the most the 60% cap allows)."""
    E = np.asarray(E, float); W = np.zeros((len(E), 4)); lo = E <= 1
    W[lo, 0] = E[lo]; W[lo, 2] = 1 - E[lo]
    W[~lo, 0] = (3 - E[~lo]) / 2; W[~lo, 1] = (E[~lo] - 1) / 2
    return W


def barbell(E):
    """Risk-on exposure through the 3x fund + Treasuries instead of SPY + 3x; the defensive book is unchanged."""
    E = np.asarray(E, float); W = np.zeros((len(E), 4)); off = np.isclose(E, FLOOR)
    W[off, 0] = FLOOR; W[off, 2] = 1 - FLOOR
    W[~off, 1] = E[~off] / 3; W[~off, 2] = 1 - E[~off] / 3
    return W


# ---- signals: functions of the month-end component matrix B (columns: 8 components + inflation) ----
below = lambda B: B[:, 0] < 0                              # S&P below its 200-day
S = lambda B: B[:, :8].sum(1)                              # the dashboard score
X = lambda B: B[:, 1:8].sum(1)                             # the score without the 200-day
SI = lambda B: B[:, :9].sum(1)                             # score + inflation component
XI = lambda B: B[:, 1:9].sum(1)
rule = lambda B: below(B) & (S(B) <= 0)                    # the current rule's defensive condition
rule_i = lambda B, t=0: below(B) & (SI(B) <= t)
part = lambda *ks: (lambda B: sum(B[:, COL[k]] for k in ks))


def avg3(B):
    x = X(B); c = np.cumsum(np.insert(x, 0, 0.0)); out = x.copy()
    out[2:] = (c[3:] - c[:-3]) / 3
    return out


def switch(cond, on, off=FLOOR):
    return lambda B: np.where(cond(B), off, on)


def tiers(sig, cuts, levels, gate=None, off=FLOOR):
    """levels[i] while sig sits in the i-th band between ascending cuts; `off` while gate(B) holds."""
    def f(B):
        E = np.asarray(levels, float)[np.searchsorted(cuts, sig(B), side="right")]
        return np.where(gate(B), off, E) if gate is not None else E
    return f


class Study:
    def __init__(self, p, A):
        self.s = Sim(p); self.A = A
        self.shifts = list(range(12, len(A) - 12, 3))
        self.ser = lambda eq: pd.Series(eq, index=self.s.idx)

    def stats(self, eq):
        r = eq[1:] / eq[:-1] - 1
        return dict(cagr=(eq[-1] / eq[0]) ** (252 / len(r)) - 1,
                    sharpe=(r - self.s.cash[1:]).mean() / r.std() * np.sqrt(252),
                    maxdd=(eq / np.maximum.accumulate(eq) - 1).min())

    def span(self, eq, a, b):
        w = self.ser(eq).loc[a:b] if b else self.ser(eq).loc[a:]
        return (w.iloc[-1] / w.iloc[0]) ** (365.25 / (w.index[-1] - w.index[0]).days) - 1

    def evaluate(self, f, mk=book, placebo=()):
        """placebo: any of 'all' (shift every signal), 'rest' (keep the real 200-day, shift the rest),
        'infl' (shift only the inflation component). Returns the share of shifted histories the real one beats."""
        A, s = self.A, self.s
        E = f(A); eq = s.run(mk(E)); m = self.stats(eq)
        m["E"] = float(E.mean()); m["eq"] = eq
        hold = self.stats(s.run(mk(np.full(len(E), m["E"]))))
        m["hold"] = hold["cagr"]; m["gain"] = m["cagr"] - hold["cagr"]
        yr = self.ser(eq).resample("YE").last().pct_change().dropna()
        m["worst_year"] = yr.min(); m["y2022"] = yr.get(pd.Timestamp("2022-12-31"), np.nan)
        for name, a, b in ERAS + HALVES:
            m[name] = self.span(eq, a, b)
        for kind in placebo:
            c = []
            for k in self.shifts:
                B = np.roll(A, k, axis=0)
                if kind == "rest":
                    B[:, 0] = A[:, 0]
                elif kind == "infl":
                    B[:, :8] = A[:, :8]
                c.append(self.stats(s.run(mk(f(B))))["cagr"])
            c = np.array(c)
            m["beat_" + kind] = float((c < m["cagr"]).mean()); m["med_" + kind] = float(np.median(c))
        return m

    def plain_rule(self, E_avg):
        """The current rule's timing with a constant risk-on exposure chosen to give the same average exposure."""
        fd = rule(self.A).mean()
        on = (E_avg - FLOOR * fd) / (1 - fd)
        eq = self.s.run(book(switch(rule, on)(self.A)))
        m = self.stats(eq)
        for name, a, b in HALVES:
            m[name] = self.span(eq, a, b)
        return m


def forward(s):
    """Per month-end decision: S&P excess return, realized volatility and worst drawdown over the following
    3 months, each measured from the close the trade would be made at."""
    t = s.dec + 1; G = s.G
    spx = G[t[1:] + 1, 0] / G[t[:-1] + 1, 0] - 1
    cash = G[t[1:] + 1, 3] / G[t[:-1] + 1, 3] - 1
    r = s.R[:, 0]
    vol = np.array([r[a + 1:b + 1].std() * np.sqrt(252) for a, b in zip(t[:-1], t[1:])])
    cum = G[1:, 0]
    dd3 = np.array([cum[a:a + 64].min() / cum[a] - 1 for a in t[:-1]])
    return pd.DataFrame({"ex": spx - cash, "spx": spx, "vol": vol, "dd3": dd3}, index=s.idx[s.dec[:-1]])


def ols(y, x):
    """Slope, heteroskedasticity-robust t-statistic and R^2 of y on x."""
    m = np.isfinite(x) & np.isfinite(y); x, y = x[m], y[m]
    if x.std() == 0:
        return np.nan, np.nan, np.nan
    Xm = np.column_stack([np.ones(len(x)), x]); b = np.linalg.lstsq(Xm, y, rcond=None)[0]
    e = y - Xm @ b; inv = np.linalg.inv(Xm.T @ Xm)
    V = inv @ (Xm.T * e ** 2) @ Xm @ inv
    return b[1], b[1] / np.sqrt(V[1, 1]), 1 - e.var() / y.var()


def infl_score(x):
    """CPI year-over-year -> component: >3% -1, 2-3% 0, 1-2% +1, 0-1% -0.5, below 0 -1."""
    return np.where(np.isnan(x), 0.0, np.where(x > .03, -1.0, np.where(x >= .02, 0.0, np.where(x >= .01, 1.0, np.where(x >= 0, -.5, -1.0)))))


def main():
    p, c = load()
    s0 = Sim(p)
    comp = c.loc[s0.idx].iloc[s0.dec][KEYS].fillna(0).values
    infl_pub, infl_2m = s0.q["infl_pub"].values[s0.dec], s0.q["infl"].values[s0.dec]
    A = np.column_stack([comp, infl_score(infl_pub)])
    st = Study(p, A); s = st.s
    assert np.abs(S(A) - s.q["score"].values[s.dec]).max() < 1e-9, "components do not add up to the tool's score"

    # the fast simulator must reproduce the engine on the current rule
    ON, OFF = (.6, .4, 0, 0), (.4, 0, .6, 0)
    e_eng, _, _ = run(p, Config(weights=dict(bull=ON, cautious=ON, defensive=OFF, crisis=OFF), start=START, infl_cap=0.04))
    cur = st.evaluate(switch(rule, 1.8), placebo=("all", "rest"))
    assert np.abs(cur["eq"] / e_eng.values - 1).max() < 1e-9, "fast simulator disagrees with the engine"
    assert abs(cur["cagr"] - metrics(e_eng, p["ret_cash"])["cagr"]) < 1e-12

    F = forward(s)
    Fm = pd.DataFrame(A[:-1], index=F.index, columns=KEYS + ["infl"])
    sig = {"Whole score": S(A), "200-day alone (±1)": A[:, 0], "Score without the 200-day": X(A),
           "  Macro (unemployment + curve + Fed)": part("unemp", "curve", "fed")(A),
           "  Valuation (CAPE + P/IE + allocation)": part("cape", "pie", "alloc")(A),
           "  VIX (from 1990)": A[:, COL["vix"]], "Inflation component (section 5)": A[:, COL["infl"]]}
    reg_eras = [("All", None, None)] + [(n, a, b) for n, a, b in ERAS[:3]]

    L = ["# Is there alpha in the score itself?\n",
         f"_Generated by `backtest/alpha_study.py` · {START[:4]}–{p.index[-1].year} · data through {p.index[-1].date()}._\n",
         "Decisions at month-end closes on lag-aware data, traded at the next close, 5 bp per unit traded. "
         "\"Exposure\" is S&P exposure as a multiple of the book: 0.4x = 40% SPY + 60% Treasuries (T-bills while CPI > 4%), "
         "1.0x = 100% SPY, 1.8x = 60% SPY + 40% 3x, 2.2x = 40% SPY + 60% 3x (the most the 60% cap on the 3x fund allows). "
         "The score sums 8 signals; \"the score without the 200-day\" is the other 7 (unemployment, VIX, CAPE, P/IE, "
         "investor allocation, yield curve, Fed).\n"]
    BL = len(L)                                           # bottom line is inserted here once the numbers exist

    # ---------------------------------------------------------------- 1. prediction
    L += ["## 1. What the score predicts\n",
          "Slope = change in the next month's annualized S&P return (over T-bills) per 1 point of the signal; t = how many "
          "standard errors that slope is from zero (about 2 or more is the usual bar). Volatility: change in next-month "
          "annualized volatility per point.\n",
          "| Signal | " + " | ".join(f"{n}: slope (t)" for n, _, _ in reg_eras) + " | Volatility: slope (t) | Volatility R² |",
          "|---|" + "---|" * (len(reg_eras) + 2)]
    reg = {}
    for name, x in sig.items():
        cells = []
        for n, a, b in reg_eras:
            m = np.ones(len(F), bool) if a is None else ((F.index >= a) & (F.index <= (b or "2100")))
            sl, t, _ = ols(F["ex"].values[m] * 12, x[:-1][m])
            reg[(name, n)] = (sl, t)
            cells.append("n/a" if not np.isfinite(sl) else f"{pts(sl, 1)} ({t:+.1f})")
        sl, t, r2 = ols(F["vol"].values, x[:-1])
        reg[(name, "vol")] = (sl, t, r2)
        L.append(f"| {name} | " + " | ".join(cells) + f" | {pts(sl, 1)} ({t:+.1f}) | {r2:.2f} |")

    # ---------------------------------------------------------------- 2. the 200-day crossed with the rest
    def cross(title, bad, lab_ok, lab_bad):
        b, x = below(A)[:-1], bad(A)[:-1]
        out = ["", title, "", "| S&P vs 200-day | Rest of the score | Months | Next-month S&P over T-bills, annualized | Volatility | Chance of a 10% drop within 3 months |",
               "|---|---|---|---|---|---|"]
        res, vols = {}, {}
        for la, ma in (("Above", ~b), ("Below", b)):
            for lx, mx in ((lab_ok, ~x), (lab_bad, x)):
                m = ma & mx; e = F["ex"].values[m]
                res[(la, lx == lab_bad)] = e; vols[(la, lx == lab_bad)] = F["vol"].values[m]
                out.append(f"| {la} | {lx} | {m.sum()} ({m.mean() * 100:.0f}%) | {pct(e.mean() * 12)} | {pct(F['vol'].values[m].mean(), 0)} | {pct((F['dd3'].values[m] <= -.10).mean(), 0)} |")
        d = {}
        for la in ("Above", "Below"):
            g, bd = res[(la, False)], res[(la, True)]
            welch = lambda u, w: (u.mean() - w.mean()) / np.sqrt(u.var(ddof=1) / len(u) + w.var(ddof=1) / len(w))
            d[la] = ((g.mean() - bd.mean()) * 12, welch(g, bd), welch(vols[(la, True)], vols[(la, False)]))
        return out, d
    t1, d1 = cross("**Split on the dashboard score (≤ 0 or > 0)** — the four boxes are the dashboard's regimes; the current rule goes defensive only in the last one.",
                   lambda B: S(B) <= 0, "Score > 0", "Score ≤ 0")
    t2, d2 = cross("**Split on the score without the 200-day (≤ −1 or higher)**", lambda B: X(B) <= -1, "Higher than −1", "−1 or lower")
    L += ["\n## 2. Where the rest of the score matters: only below the 200-day\n",
          f"The 200-day and the rest of the score are nearly unrelated (correlation {np.corrcoef(A[:, 0], X(A))[0, 1]:.2f}), "
          "so they can be crossed:"] + t1 + t2 + [
          "",
          f"Return gap between a good and a bad reading (second table): above the 200-day {pts(d2['Above'][0], 1)} pts/yr "
          f"(t = {d2['Above'][1]:.1f}); below it {pts(d2['Below'][0], 1)} pts/yr (t = {d2['Below'][1]:.1f}, short of the usual bar of 2 "
          f"because months below the 200-day are few and wild). The volatility gap below the 200-day is solid (t = {d2['Below'][2]:.1f}). "
          f"On the dashboard-score split the return gaps are {pts(d1['Above'][0], 1)} above (t = {d1['Above'][1]:.1f}) and "
          f"{pts(d1['Below'][0], 1)} below (t = {d1['Below'][1]:.1f}).\n"]

    # ---------------------------------------------------------------- 3. unlevered
    U = {}
    def u(key, label, f, placebo=("all",), on=1.0):
        U[key] = dict(label=label, **st.evaluate(f, placebo=placebo))
    hold1 = st.evaluate(lambda B: np.full(len(B), 1.0))
    hold04 = st.evaluate(lambda B: np.full(len(B), FLOOR))
    u("ma", "200-day only (below → de-gross)", switch(below, 1.0))
    u("rule", "Current rule's signal (below 200-day and score ≤ 0)", switch(rule, 1.0), ("all", "rest"))
    u("rule-2", "Below 200-day and score ≤ −2", switch(lambda B: below(B) & (S(B) <= -2), 1.0), ("all", "rest"))
    for t in (-3, -2, -1, 0):
        u(f"s{t}", f"Score alone ≤ {num(t)}", switch(lambda B, t=t: S(B) <= t, 1.0), ("all", "rest"))
    for t in (-3, -2, -1, 0):
        u(f"x{t}", f"Score without the 200-day ≤ {num(t)}", switch(lambda B, t=t: X(B) <= t, 1.0))
    u("x_novix", "…without the 200-day and without VIX ≤ −1", switch(lambda B: X(B) - B[:, COL["vix"]] <= -1, 1.0))
    u("x_flip", "…without the 200-day, VIX sign flipped ≤ −1", switch(lambda B: X(B) - 2 * B[:, COL["vix"]] <= -1, 1.0))
    u("x_avg", "…without the 200-day, 3-month average ≤ −2", switch(lambda B: avg3(B) <= -2, 1.0))
    u("macro", "Macro only (unemployment + curve + Fed) ≤ 0", switch(lambda B: part("unemp", "curve", "fed")(B) <= 0, 1.0))
    u("val", "Valuation only (CAPE + P/IE + allocation) ≤ −1.5", switch(lambda B: part("cape", "pie", "alloc")(B) <= -1.5, 1.0))
    u("or", "Below 200-day OR score without the 200-day ≤ −3", switch(lambda B: below(B) | (X(B) <= -3), 1.0), ("all", "rest"))
    u("three", "Three steps: 100% / 70% if one of (below 200-day, rest ≤ −1) / 40% if both",
      lambda B: np.where(below(B) & (X(B) <= -1), FLOOR, np.where(below(B) | (X(B) <= -1), 0.7, 1.0)), ("all", "rest"))

    def beat(m, k):
        return f"{m['beat_' + k] * 100:.0f}%" if ("beat_" + k) in m else "—"
    L += ["## 3. In or de-grossed SPY, no leverage\n",
          "In = 100% SPY. De-grossed = 40% SPY + 60% Treasuries (T-bills while CPI > 4%).\n",
          "- **Same-exposure hold**: always holding the rule's average SPY weight. **Timing gain** = CAGR minus that.",
          "- **Beats shifted histories**: the same signal slid forward by 1 to 60+ years "
          f"({len(st.shifts)} different shifts, wrapping around), so it keeps its own habits but loses its timing. "
          "The figure is the share of those the real one beats; 95%+ is the usual bar, about 50% means no timing skill. "
          "\"Rest shifted\" keeps the real 200-day and shifts only the other seven signals, so it tests what the rest of the score adds.\n",
          "| Rule (de-gross when…) | CAGR | Sharpe | Max DD | Avg SPY weight | Same-exposure hold | Timing gain | Beats shifted: all | Beats shifted: rest only | "
          + " | ".join(n for n, _, _ in ERAS) + " |", "|---|" + "---|" * (8 + len(ERAS))]
    def urow(label, m):
        return (f"| {label} | {pct(m['cagr'], 2)} | {m['sharpe']:.2f} | {pct(m['maxdd'], 0)} | {pct(m['E'], 0)} | {pct(m['hold'], 2)} | "
                f"{pts(m['gain'])} | {beat(m, 'all')} | {beat(m, 'rest')} | " + " | ".join(pct(m[n]) for n, _, _ in ERAS) + " |")
    L.append(urow("Always 100% SPY", hold1))
    L.append(urow("Always 40% SPY + 60% Treasuries", hold04))
    for k, m in U.items():
        L.append(urow(("**" + m["label"] + "**") if k == "rule" else m["label"], m))

    # ---------------------------------------------------------------- 4. leverage
    V = {}
    def v(key, group, label, f, mk=book, placebo=("rest",)):
        m = st.evaluate(f, mk, placebo)
        m.update(label=label, group=group)
        pr = st.plain_rule(m["E"]); m["plain"], m["plain_dd"], m["plain_sh"] = pr["cagr"], pr["maxdd"], pr["sharpe"]
        V[key] = m
    for e in (1.0, 1.4, 1.8, 2.2):
        v(f"hold{e}", "Never switch", f"Always {e:.1f}x", lambda B, e=e: np.full(len(B), e), placebo=())
    for e in (1.0, 1.4, 1.8, 2.2):
        v(f"rule{e}", "Current rule, different risk-on size", ("**Current rule: 1.8x / 0.4x**" if e == 1.8 else f"Rule with {e:.1f}x risk-on"), switch(rule, e))
    v("ma1.8", "Current rule, different risk-on size", "Plain 200-day, 1.8x / 0.4x", switch(below, 1.8), placebo=())
    g = "Score as the leverage dial (defensive exactly as the current rule)"
    v("dial_3", g, "Score ≤ 0: 1.0x · 0.5 to 1.5: 1.4x · ≥ 2: 1.8x", tiers(S, [.25, 1.75], [1.0, 1.4, 1.8], rule))
    v("dial_g", g, "Score < 1: 1.0x · ≥ 1: 1.8x", tiers(S, [.75], [1.0, 1.8], rule))
    v("dial_a", g, "Score < 2: 1.0x · ≥ 2: 1.8x", tiers(S, [1.75], [1.0, 1.8], rule))
    v("dial_b", g, "Score < 2: 1.4x · ≥ 2: 2.2x", tiers(S, [1.75], [1.4, 2.2], rule))
    v("dial_c", g, "Score < 2: 1.8x · ≥ 2: 2.2x", tiers(S, [1.75], [1.8, 2.2], rule))
    v("dial_d", g, "Score < 3: 1.0x · ≥ 3: 2.2x", tiers(S, [2.75], [1.0, 2.2], rule))
    v("dial_e", g, "Score ≤ 0: 1.0x · > 0: 1.8x (de-lever in the dashboard's \"cautious\" regime)", tiers(S, [.25], [1.0, 1.8], rule))
    v("dial_f", g, "Score ≤ 0: 1.4x · > 0: 2.2x", tiers(S, [.25], [1.4, 2.2], rule))
    v("inv_a", g, "_Upside-down check:_ score < 2: 2.2x · ≥ 2: 1.4x", tiers(S, [1.75], [2.2, 1.4], rule))
    v("inv_b", g, "_Upside-down check:_ score ≤ 0: 1.8x · > 0: 1.0x", tiers(S, [.25], [1.8, 1.0], rule))
    g = "Stricter or looser defensive trigger (1.8x otherwise)"
    v("gate-2", g, "Defensive only if below 200-day and score ≤ −2", switch(lambda B: below(B) & (S(B) <= -2), 1.8))
    v("gate-1", g, "Defensive only if below 200-day and score ≤ −1", switch(lambda B: below(B) & (S(B) <= -1), 1.8))
    v("gate+1", g, "Defensive if below 200-day and score ≤ +1", switch(lambda B: below(B) & (S(B) <= 1), 1.8))
    v("gate_or", g, "Defensive if below 200-day OR rest of score ≤ −3", switch(lambda B: below(B) | (X(B) <= -3), 1.8))
    v("mid", g, "Below 200-day but score > 0: 1.0x instead of staying 1.8x", lambda B: np.where(rule(B), FLOOR, np.where(below(B), 1.0, 1.8)))
    g = "Score alone, no 200-day gate"
    v("alone_a", g, "Score ≤ −2: 0.4x · otherwise 1.8x", tiers(S, [-1.75], [FLOOR, 1.8]))
    v("alone_b", g, "Score ≤ −2: 0.4x · ≥ 2: 1.8x · between: 1.0x", tiers(S, [-1.75, 1.75], [FLOOR, 1.0, 1.8]))
    v("alone_c", g, "Score ≤ −2: 0.4x · ≤ 0: 1.4x · above: 2.2x", tiers(S, [-1.75, .25], [FLOOR, 1.4, 2.2]))
    v("prop_a", g, "Proportional: exposure = 1.0 + 0.3 × score (kept within 0.4x–2.2x)", lambda B: np.clip(1.0 + .3 * S(B), FLOOR, 2.2))
    v("prop_b", g, "Proportional: exposure = 1.3 + 0.3 × score", lambda B: np.clip(1.3 + .3 * S(B), FLOOR, 2.2))
    v("xalone", g, "Score without the 200-day ≤ −1: 0.4x · otherwise 1.8x", tiers(X, [-.75], [FLOOR, 1.8]))
    g = "Leverage through 3x + Treasuries instead of SPY + 3x (current rule's timing)"
    v("bb60", g, "Risk-on 60% 3x + 40% Treasuries (1.8x)", switch(rule, 1.8), barbell)
    v("bb50", g, "Risk-on 50% 3x + 50% Treasuries (1.5x)", switch(rule, 1.5), barbell)
    v("bb40", g, "Risk-on 40% 3x + 60% Treasuries (1.2x)", switch(rule, 1.2), barbell)

    L += ["\n## 4. Ways to use leverage (never more than 60% in the 3x fund)\n",
          "- **Plain rule at the same exposure**: the current rule's timing with one constant risk-on size chosen to give the same "
          "average exposure. It answers \"did this structure do anything a simpler leverage setting wouldn't?\"",
          "- **Beats shifted**: real 200-day, the other seven signals shifted in time (as in section 3).\n",
          "| Structure | CAGR | Sharpe | Max DD | Worst year | Avg exposure | Plain rule at same exposure: CAGR / Sharpe / max DD | Beats shifted: rest only | "
          + " | ".join(n for n, _, _ in ERAS) + " |", "|---|" + "---|" * (7 + len(ERAS))]
    last = None
    for k, m in V.items():
        if m["group"] != last:
            last = m["group"]; L.append(f"| _{last}_ |" + " |" * (7 + len(ERAS)))
        plain = "—" if m["group"] in ("Never switch", "Current rule, different risk-on size") else f"{pct(m['plain'], 2)} / {m['plain_sh']:.2f} / {pct(m['plain_dd'], 0)}"
        L.append(f"| {m['label']} | {pct(m['cagr'], 2)} | {m['sharpe']:.2f} | {pct(m['maxdd'], 0)} | {pct(m['worst_year'], 0)} | {m['E']:.2f}x | {plain} | "
                 f"{beat(m, 'rest')} | " + " | ".join(pct(m[n]) for n, _, _ in ERAS) + " |")

    # ---------------------------------------------------------------- 5. inflation component
    x = infl_pub[:-1]
    L += ["\n## 5. An inflation component in the score\n",
          "CPI year-over-year: above 3% → −1 · 2–3% → 0 · 1–2% → +1 · 0–1% → −0.5 · below 0 → −1. "
          "Timed on the real release calendar: a month's CPI is published in the middle of the following month, so each "
          "month-end decision uses the prior month's figure (the backtest's older setting waited one more month; both are shown).\n",
          "**What followed each inflation reading**\n",
          "| CPI year-over-year | Component | Months | Next-month S&P, annualized | Over T-bills | Volatility |", "|---|---|---|---|---|---|"]
    ib = {}
    for lab, sc, m in [("Above 3%", "−1", x > .03), ("2–3%", "0", (x >= .02) & (x <= .03)), ("1–2%", "+1", (x >= .01) & (x < .02)),
                       ("0–1%", "−0.5", (x >= 0) & (x < .01)), ("Below 0", "−1", x < 0)]:
        ib[lab] = (int(m.sum()), F["ex"].values[m].mean() * 12)
        L.append(f"| {lab} | {sc} | {m.sum()} | {pct(F['spx'].values[m].mean() * 12)} | {pct(F['ex'].values[m].mean() * 12)} | {pct(F['vol'].values[m].mean(), 0)} |")
    neg = F.index[x < 0]
    sl_i, t_i = reg[("Inflation component (section 5)", "All")]

    I = {}
    def iv(key, label, f, placebo=("infl",), study=st):
        I[key] = dict(label=label, **study.evaluate(f, placebo=placebo))
    st2 = Study(p, np.column_stack([comp, infl_score(infl_2m)]))
    st3 = Study(p, np.column_stack([comp, np.where(infl_pub < .01, 0.0, infl_score(infl_pub))]))
    for on, tag in ((1.8, "1.8x / 0.4x"), (1.0, "no leverage, 1.0x / 0.4x")):
        iv(f"now{on}", f"**Current rule** (below 200-day and score ≤ 0), {tag}", switch(rule, on), ())
        iv(f"r0{on}", f"Rule with inflation in the score (score ≤ 0), {tag}", switch(lambda B: rule_i(B, 0), on))
        iv(f"r-1{on}", f"Rule with inflation in the score, threshold moved to ≤ −1, {tag}", switch(lambda B: rule_i(B, -1), on))
        if on > 1:
            iv("r0_2m", f"…score ≤ 0, on the older 2-month CPI lag, {tag}", switch(lambda B: rule_i(B, 0), on), ("infl",), st2)
            iv("r0_z", f"…score ≤ 0, with readings under 1% scored 0 instead of −0.5 / −1, {tag}", switch(lambda B: rule_i(B, 0), on), ("infl",), st3)
            for t in (-3, -2, -1):
                iv(f"a{t}", f"Score alone ≤ {num(t)}, {tag}", switch(lambda B, t=t: S(B) <= t, on), ())
                iv(f"ai{t}", f"Score + inflation alone ≤ {num(t)}, {tag}", switch(lambda B, t=t: SI(B) <= t, on))
            iv("only", f"Inflation as its own switch: defensive while CPI > 3%, {tag}", switch(lambda B: B[:, COL["infl"]] <= -.75, on), ())
    iv("dial_i", "Leverage dial on score + inflation: < 2: 1.0x · ≥ 2: 1.8x (defensive as the rule with inflation)",
       tiers(SI, [1.75], [1.0, 1.8], lambda B: rule_i(B, 0)))
    iv("dial_n", "…the same dial on the score without inflation (from section 4)", tiers(S, [1.75], [1.0, 1.8], rule), ())
    L += ["", f"Regression (section 1): {pts(sl_i, 1)} pts/yr of next-month return per point of the component, t = {t_i:+.1f}. "
          f"The two lowest buckets are tiny samples; the {len(neg)} below-zero months are all in "
          f"{', '.join(str(y) for y in sorted(set(neg.year)))}.\n",
          "**In the rule and in score-alone versions.** \"Beats shifted\" here shifts only the inflation component and keeps everything else real.\n",
          "| Rule | CAGR | Sharpe | Max DD | 2022 | Avg exposure | Beats shifted: inflation only | " + " | ".join(n for n, _, _ in ERAS) + " |",
          "|---|" + "---|" * (6 + len(ERAS))]
    for k, m in I.items():
        L.append(f"| {m['label']} | {pct(m['cagr'], 2)} | {m['sharpe']:.2f} | {pct(m['maxdd'], 0)} | {pct(m['y2022'], 0)} | {m['E']:.2f}x | {beat(m, 'infl')} | "
                 + " | ".join(pct(m[n]) for n, _, _ in ERAS) + " |")
    diff_lag = int((infl_score(infl_pub) != infl_score(infl_2m)).sum())
    s.hot = s.q["infl_pub"].fillna(0).values > 0.04
    tb = st.stats(s.run(book(switch(rule, 1.8)(A))))
    s.hot = s.q["infl"].fillna(0).values > 0.04
    L += ["", f"The release-calendar change alters the component in {diff_lag} of {len(A)} months. Applied to the existing "
          f"\"T-bills instead of Treasuries while CPI > 4%\" switch it changes the current rule from {pct(cur['cagr'], 2)} to {pct(tb['cagr'], 2)}/yr.\n"]

    # ---------------------------------------------------------------- 6. pick on one half, test on the other
    fams = [
        ("No leverage: score alone ≤ T", [(f"T = {num(t)}", switch(lambda B, t=t: S(B) <= t, 1.0)) for t in (-3, -2, -1, 0)], "hold1"),
        ("No leverage: score without the 200-day ≤ T", [(f"T = {num(t)}", switch(lambda B, t=t: X(B) <= t, 1.0)) for t in (-3, -2, -1, 0)], "hold1"),
        ("Leverage: defensive if below 200-day and score ≤ T", [(f"T = {num(t)}", switch(lambda B, t=t: below(B) & (S(B) <= t), 1.8)) for t in (-2, -1, 0, 1)], "ma"),
        ("Leverage dial: 1.0x below the cut, 1.8x at or above", [(f"cut = {c}", tiers(S, [c - .25], [1.0, 1.8], rule)) for c in (1, 2, 3)], "plain"),
        ("Rule with inflation in the score ≤ T", [(f"T = {num(t)}", switch(lambda B, t=t: rule_i(B, t), 1.8)) for t in (-1, 0, 1)], "rule"),
    ]
    bench = {"hold1": ("always 100% SPY", hold1), "ma": ("plain 200-day 1.8x/0.4x", V["ma1.8"]), "rule": ("current rule", cur)}
    L += ["## 6. Chosen on one half of history, tested on the other\n",
          "For each family the setting with the best CAGR in one half is scored in the other half, next to a benchmark that "
          "needed no choosing.\n",
          "| Family | Chosen on | Setting | Its CAGR in the other half | Benchmark in the other half | Difference | Rank among the family there |",
          "|---|---|---|---|---|---|---|"]
    split = []
    for fam, members, bk in fams:
        res = [(n, st.evaluate(f)) for n, f in members]
        for (h_in, _, _), (h_out, _, _) in ((HALVES[0], HALVES[1]), (HALVES[1], HALVES[0])):
            n, m = max(res, key=lambda r: r[1][h_in])
            rank = 1 + sum(o[h_out] > m[h_out] for _, o in res)
            bn, bm = bench[bk] if bk != "plain" else ("plain rule at the same average exposure", st.plain_rule(m["E"]))
            d = m[h_out] - bm[h_out]; split.append(d)
            L.append(f"| {fam} | {h_in} | {n} | {pct(m[h_out], 2)} | {pct(bm[h_out], 2)} ({bn}) | {pts(d)} | {rank} of {len(res)} |")

    # ---------------------------------------------------------------- bottom line
    xs = {t: U[f"x{t}"] for t in (-3, -2, -1, 0)}
    bt = max(xs, key=lambda t: xs[t]["cagr"]); best_x = xs[bt]
    others = [t for t in xs if t != bt]
    best_s = max((U[f"s{t}"] for t in (-3, -2, -1, 0)), key=lambda m: m["cagr"])
    dials = [V[k] for k in ("dial_3", "dial_g", "dial_a", "dial_b", "dial_c", "dial_d", "dial_e", "dial_f")]
    dg = [m["cagr"] - m["plain"] for m in dials]
    ig = [V[k]["cagr"] - V[k]["plain"] for k in ("inv_a", "inv_b")]
    sx = reg[("Score without the 200-day", "All")]
    vx, vt = reg[("Score without the 200-day", "vol")], reg[("200-day alone (±1)", "vol")]
    si = [reg[("Inflation component (section 5)", n)][0] for n, _, _ in ERAS[:3]]
    fam_x = [d for d in split[2:4]]
    B_ = ["## Bottom line\n",
          f"- **There is some signal in the score apart from the 200-day, but it is modest and largely overlaps with what the 200-day catches.** "
          f"With no leverage and no 200-day input at all, de-grossing when the other seven signals sum to {num(bt)} or lower made "
          f"{pct(best_x['cagr'], 2)}/yr at Sharpe {best_x['sharpe']:.2f} and max DD {pct(best_x['maxdd'], 0)}, against {pct(hold1['cagr'], 2)}, "
          f"{hold1['sharpe']:.2f} and {pct(hold1['maxdd'], 0)} for always holding SPY. That is {pts(best_x['gain'])} pts/yr more than always holding "
          f"its average SPY weight ({pct(best_x['E'], 0)}), and better than {best_x['beat_all'] * 100:.0f}% of shifted histories. On the same measure the "
          f"plain 200-day gains {pts(U['ma']['gain'])} and the two combined (the current rule's signal) {pts(U['rule']['gain'])}: they do not stack.",
          f"- **It is fragile to the threshold.** At {', '.join(num(t) for t in others)} the same test gives timing gains of "
          f"{', '.join(pts(xs[t]['gain']) for t in others)} and beats {', '.join(f'{xs[t]['beat_all'] * 100:.0f}%' for t in others)} of shifted histories. "
          f"Picked on one half of history and tested on the other (section 6), it made {pts(fam_x[0])} and {pts(fam_x[1])} pts/yr against always holding SPY"
          f"{', so it did not hold up out of sample' if max(fam_x) <= 0 else ''}.",
          f"- **With the 200-day inside it, the score alone matches the 200-day but does not beat it:** best threshold {pct(best_s['cagr'], 2)}/yr, "
          f"Sharpe {best_s['sharpe']:.2f}, against {pct(U['ma']['cagr'], 2)} / {U['ma']['sharpe']:.2f} for the plain 200-day and "
          f"{pct(U['rule']['cagr'], 2)} / {U['rule']['sharpe']:.2f} for the current rule's signal.",
          f"- **Month by month it forecasts risk, not return.** Per point, the score without the 200-day moves the next month's expected return by "
          f"{pts(sx[0], 1)} pts/yr (t = {sx[1]:.1f}, not distinguishable from zero; {pts(reg[('Score without the 200-day', '2009–26')][0], 1)} since 2009). "
          f"It does forecast volatility (t = {vx[1]:.1f}), less strongly than the 200-day (t = {vt[1]:.1f}).",
          f"- **Where it earns its keep is below the 200-day** (section 2). Above the 200-day a bad reading costs {mag(d2['Above'][0])} pts/yr "
          f"(t = {d2['Above'][1]:.1f}). Below it, months with the rest of the score at −1 or lower trailed the others by {mag(d2['Below'][0])} pts/yr "
          f"(t = {d2['Below'][1]:.1f}) and were far more volatile (t = {d2['Below'][2]:.1f}). That is the job the current rule already gives the score: "
          "telling harmless dips below the 200-day from dangerous ones.",
          "- **Leverage: more of it buys return and drawdown in proportion.** Rule at 1.0x / 1.4x / 1.8x / 2.2x risk-on: "
          + " · ".join(f"{pct(V[f'rule{e}']['cagr'], 1)} with max DD {pct(V[f'rule{e}']['maxdd'], 0)}" for e in (1.0, 1.4, 1.8, 2.2))
          + f"; Sharpe {V['rule1.0']['sharpe']:.2f} falling to {V['rule2.2']['sharpe']:.2f}.",
          f"- **The score as a leverage dial: a small edge that is not reliable.** Levering up only when the score is high made {pts(min(dg))} to {pts(max(dg))} "
          f"pts/yr against the plain rule run at the same average exposure, ahead in {sum(x > 0 for x in dg)} of {len(dg)} versions; the upside-down versions (more leverage when the score is low) "
          f"made {pts(ig[0])} and {pts(ig[1])}. Sharpe {min(m['sharpe'] for m in dials):.2f}–{max(m['sharpe'] for m in dials):.2f} against "
          f"{V['rule1.8']['sharpe']:.2f} for the current rule. Picked on one half of history and tested on the other, the dial was "
          f"{pts(split[6])} and {pts(split[7])} against the plain rule at the same exposure.",
          f"- **Other structures added nothing.** Score-only tiers and proportional sizing: {pts(min(V[k]['cagr'] - V[k]['plain'] for k in ('alone_a', 'alone_b', 'alone_c', 'prop_a', 'prop_b', 'xalone')))} to "
          f"{pts(max(V[k]['cagr'] - V[k]['plain'] for k in ('alone_a', 'alone_b', 'alone_c', 'prop_a', 'prop_b', 'xalone')))} against the plain rule at the same exposure. "
          f"3x + Treasuries instead of SPY + 3x: {pct(V['bb60']['cagr'], 2)} against {pct(V['rule1.8']['cagr'], 2)}. A stricter trigger (defensive only if below "
          f"the 200-day and score ≤ −2): {pct(V['gate-2']['cagr'], 2)} and {pct(V['gate-2']['Last 5 yrs'])} over the last 5 years, but that is what the plain rule "
          f"makes at the same average exposure ({pct(V['gate-2']['plain'], 2)}), and it was the worse choice in 1962–89 ({pct(V['gate-2']['1962–89'])} against {pct(cur['1962–89'])}).",
          f"- **Inflation component: a small plus.** Higher inflation was followed by weaker markets in each era (slope {', '.join(pts(x, 1) for x in si)} "
          f"pts/yr per point, none significant alone; {pts(sl_i, 1)} overall, t = {t_i:.1f}). In the rule it adds {pts(I['r01.8']['cagr'] - cur['cagr'])} pts/yr with the threshold "
          f"left at 0 and {pts(I['r-11.8']['cagr'] - cur['cagr'])} with it moved to −1, beating {I['r01.8']['beat_infl'] * 100:.0f}% and "
          f"{I['r-11.8']['beat_infl'] * 100:.0f}% of histories with only inflation shifted. In the leverage dial it lifts Sharpe from "
          f"{I['dial_n']['sharpe']:.2f} to {I['dial_i']['sharpe']:.2f}. It does not change 2022 ({pct(I['r01.8']['y2022'], 0)} either way) or the last 5 years. "
          f"The −1 for deflation is not supported by the {ib['Below 0'][0]} months there are ({pct(ib['Below 0'][1], 0)} annualized afterwards); "
          + ("scoring readings under 1% as 0 instead makes no difference to the rule (those months never decided a switch). "
             if abs(I['r0_z']['cagr'] - I['r01.8']['cagr']) < 5e-5 else
             f"scoring readings under 1% as 0 instead gives {pct(I['r0_z']['cagr'], 2)} against {pct(I['r01.8']['cagr'], 2)}. ") +
          f"Using the real release calendar instead of the 2-month lag: {pct(I['r01.8']['cagr'], 2)} against {pct(I['r0_2m']['cagr'], 2)}.",
          f"- **Out-of-sample check (section 6):** settings picked on one half of history beat their no-choice benchmark in the other half in "
          f"{sum(d > 0 for d in split)} of {len(split)} cases, by {pts(float(np.median(split)))} pts/yr at the median.",
          f"- Differences under about 0.3 pts/yr are inside the noise from data revisions alone. This page tries about "
          f"{len(U) + len(V) + len(I) + sum(len(f[1]) for f in fams)} variants; a few will look good by luck.\n"]
    L[BL:BL] = B_

    os.makedirs(OUT, exist_ok=True)
    with open(os.path.join(OUT, "ALPHA.md"), "w") as fh:
        fh.write("\n".join(L) + "\n")
    print("\n".join(B_))
    print("wrote report/ALPHA.md")


if __name__ == "__main__":
    main()
