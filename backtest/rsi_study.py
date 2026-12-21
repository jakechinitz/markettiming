#!/usr/bin/env python3
"""Does adding an RSI "buy oversold" rule improve the timing strategy?

Tests the standard ways to use RSI on top of the rule (risk-on 60% SPY + 40% 3x;
defensive 40% SPY + 60% Treasuries, T-bills while CPI > 4%), at textbook
thresholds plus a sweep around them, and an event study of what the S&P did
after oversold readings.

    python rsi_study.py          -> report/RSI.md
"""
import dataclasses, math, os, sys
import numpy as np
import pandas as pd

from market import build_panel
from engine import Config, REGIMES, BOOST, run, metrics, plan

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "report")
START = "1962-02-01"
ON, OFF, BOOSTED = (.6, .4, 0, 0), (.4, 0, .6, 0), (.4, .6, 0, 0)       # BOOSTED = max 60% in 3x
WINDOWS = {"1962–89": ("1962-02-01", "1989-12-31"), "1990–2008": ("1990-01-01", "2008-12-31"), "2009–26": ("2009-01-01", None)}


def rsi(price, n):
    """Wilder's RSI."""
    d = price.diff()
    up = d.clip(lower=0).ewm(alpha=1 / n, adjust=False).mean()
    dn = (-d.clip(upper=0)).ewm(alpha=1 / n, adjust=False).mean()
    return 100 - 100 / (1 + up / dn)


def add_indicators(p):
    p = p.copy()
    p["rsi14"], p["rsi2"], p["ma5"] = rsi(p.sp, 14), rsi(p.sp, 2), p.sp.rolling(5).mean()
    m = p.sp.groupby(p.index.to_period("M")).last()                 # month-end closes
    mr = rsi(m, 14)
    p["mrsi14"] = mr.reindex(p.index.to_period("M")).values         # known from that month's last close
    return p


def overlay_plan(kind, th):
    """Month-end decisions from the dashboard rule, plus an RSI overlay that can trade any day."""
    def fn(p, cfg):
        base_out, reg0 = plan(p, dataclasses.replace(cfg, plan_fn=None, check="M"))
        r14, r2, mr = p.rsi14.values, p.rsi2.values, p.mrsi14.values
        sp, ma5, ma200, sc = p.sp.values, p.ma5.values, p.ma200.values, p.score.values
        out = np.full(len(p), -1, dtype=np.int8)
        base, cur, on = reg0, reg0, False
        for i in range(len(p)):
            me = base_out[i] >= 0
            if me:
                base = base_out[i]
            defensive, riskon = base in (2, 3), base in (0, 1)
            if kind in ("me_override", "monthly_rsi", "score_plus1"):            # month-end only
                if me:
                    x = {"me_override": r14[i] < th, "monthly_rsi": mr[i] < th,
                         "score_plus1": r14[i] < th and sc[i] + 1 > 0}[kind]
                    on = defensive and x
                desired = 0 if on else base
            elif kind == "im_override":          # while defensive: buy the first oversold day, hold to month-end
                if me or not defensive:
                    on = False
                if defensive and not on and r14[i] < th:
                    on = True
                desired = 0 if on else base
            elif kind == "bounce":               # while defensive: RSI(2) oversold -> risk-on until close > 5-day MA
                if not defensive:
                    on = False
                elif on:
                    on = not (sp[i] > ma5[i])
                else:
                    on = r2[i] < th
                desired = 0 if on else base
            elif kind == "boost2":               # Connors: risk-on + above 200d + RSI(2) oversold -> max 3x until close > 5-day MA
                if not riskon:
                    on = False
                elif on:
                    on = not (sp[i] > ma5[i])
                else:
                    on = r2[i] < th and sp[i] > ma200[i]
                desired = BOOST if on else base
            elif kind == "boost14":              # risk-on + RSI(14) oversold -> max 3x until RSI(14) > 50
                if not riskon:
                    on = False
                elif on:
                    on = not (r14[i] > 50)
                else:
                    on = r14[i] < th
                desired = BOOST if on else base
            else:
                raise ValueError(kind)
            if me or desired != cur:
                out[i] = cur = desired
        return out, reg0
    return fn


VARIANTS = [
    # key, label, kind, textbook threshold, sweep, idea
    ("me", "Don't go defensive when oversold (month-end RSI14)", "me_override", 30, (20, 25, 30, 35, 40)),
    ("sc", "RSI14 oversold adds +1 to the score (month-end)", "score_plus1", 30, (25, 30, 35)),
    ("im", "Buy oversold intramonth while defensive (RSI14)", "im_override", 30, (20, 25, 30, 35)),
    ("bo", "Bounce trade while defensive (RSI2, exit > 5-day MA)", "bounce", 10, (5, 10, 15)),
    ("b2", "Connors boost to 60% 3x while risk-on (RSI2)", "boost2", 10, (5, 10, 15)),
    ("b14", "Boost to 60% 3x while risk-on (RSI14, exit > 50)", "boost14", 30, (25, 30, 35)),
    ("mr", "Monthly RSI14 capitulation -> risk-on", "monthly_rsi", 30, (25, 30, 35)),
]


ERAS = [("1962–79", "1962-02-01", "1979-12-31"), ("1980–89", "1980-01-01", "1989-12-31"),
        ("1990–99", "1990-01-01", "1999-12-31"), ("2000–08", "2000-01-01", "2008-12-31"),
        ("2009–16", "2009-01-01", "2016-12-31"), ("2017–26", "2017-01-01", None)]
NOISE = 0.003      # one Fed data revision moved the base result by 0.25%/yr


def avg_exposure(held, on=ON):
    """Average S&P exposure (3x counts triple) given the book held each day."""
    ex = np.array([w[0] + 3 * w[1] for w in (on, on, OFF, OFF, BOOSTED)])
    return float(ex[held.values.astype(int)].mean())


def evaluate(p, plan_fn=None, exec_lag=1, on=ON, start=START, end=None):
    cfg = Config(weights=dict(bull=on, cautious=on, defensive=OFF, crisis=OFF, boost=BOOSTED),
                 start=start, end=end, infl_cap=0.04, plan_fn=plan_fn, exec_lag=exec_lag)
    eq, held, st = run(p, cfg)
    m = metrics(eq, p["ret_cash"])
    yrs = (eq.index[-1] - eq.index[0]).days / 365.25
    m["trades_py"] = max(0.0, st["trades"] / yrs - 12)    # beyond the 12 month-end rebalances
    m["held"] = held
    m["expo"] = avg_exposure(held, on)
    for k, (a, b) in WINDOWS.items():
        w = eq.loc[a:b] if b else eq.loc[a:]
        m["c_" + k] = (w.iloc[-1] / w.iloc[0]) ** (252 / len(w)) - 1 if len(w) > 1 else float("nan")
    return m


def pct(v, d=1):
    return "—" if v is None or (isinstance(v, float) and math.isnan(v)) else f"{100 * v:.{d}f}%"


def event_study(p):
    f5, f21, f63 = p.sp.shift(-5) / p.sp - 1, p.sp.shift(-21) / p.sp - 1, p.sp.shift(-63) / p.sp - 1
    below = p.sp < p.ma200
    rows = []
    q = p.loc[START:]
    cases = [("RSI14 < 30, below 200d (oversold in a downtrend)", (q.rsi14 < 30) & below.loc[START:], below.loc[START:]),
             ("RSI14 < 30, above 200d", (q.rsi14 < 30) & ~below.loc[START:], ~below.loc[START:]),
             ("RSI2 < 10, above 200d (Connors setup)", (q.rsi2 < 10) & ~below.loc[START:], ~below.loc[START:]),
             ("RSI2 < 10, below 200d", (q.rsi2 < 10) & below.loc[START:], below.loc[START:])]
    for name, sig, ref in cases:
        for k, (a, b) in WINDOWS.items():
            s = sig.loc[a:b] if b else sig.loc[a:]
            r = ref.loc[a:b] if b else ref.loc[a:]
            days = s[s].index
            episodes = int((s & ~s.shift(1, fill_value=False)).sum())
            rows.append(dict(case=name, window=k, days=len(days), episodes=episodes,
                             f5=f5.loc[days].mean(), f5_ref=f5.loc[r[r].index].mean(),
                             f21=f21.loc[days].mean(), f21_ref=f21.loc[r[r].index].mean(),
                             f63=f63.loc[days].mean(), f63_ref=f63.loc[r[r].index].mean(),
                             hit21=(f21.loc[days] > 0).mean()))
    return pd.DataFrame(rows)


def main():
    os.makedirs(OUT, exist_ok=True)
    p = add_indicators(build_panel())
    base = evaluate(p)
    res = {}
    for key, label, kind, tb, sweep in VARIANTS:
        for th in sweep:
            for lag in (1, 0):
                res[(key, th, lag)] = evaluate(p, overlay_plan(kind, th), lag)
    base0 = evaluate(p, None, 0)

    d = {key: res[(key, tb, 1)]["cagr"] - base["cagr"] for key, label, kind, tb, sweep in VARIANTS}
    names = {key: label for key, label, kind, tb, sweep in VARIANTS}
    groups = [("Lowered returns by more than the noise level", [k for k in d if d[k] < -NOISE]),
              ("Within noise", [k for k in d if abs(d[k]) <= NOISE]),
              ("Added more than the noise level", [k for k in d if d[k] > NOISE])]
    summary = "\n".join(f"- **{txt} ({len(ks)}):** " + " · ".join(f"{names[k]} {100 * d[k]:+.2f}" for k in ks)
                        for txt, ks in groups if ks)

    L = ["# Does an RSI \"buy oversold\" rule help?\n",
         f"_Generated by `backtest/rsi_study.py` · {START[:4]}–{p.index[-1].year} · data through {p.index[-1].date()}._\n",
         "Base rule: month-end, S&P below its 200-day **and** score ≤ 0 → 40% SPY + 60% Treasuries (T-bills while CPI > 4%); "
         "otherwise 60% SPY + 40% 3x. Each variant adds one RSI rule that can trade on any day. \"Boost\" means moving to the "
         "maximum 40% SPY + 60% 3x. Signals are computed at the close; trades happen at the next close (a same-close version "
         f"is shown too, since mean-reversion edges fade within days). For scale: a single Fed data revision moved the base "
         f"result by 0.25%/yr, so differences under ~{100 * NOISE:.1f} pts are noise.\n",
         f"**Bottom line** (CAGR change vs the base rule in pts/yr, textbook thresholds):\n\n{summary}\n",
         "## Results at textbook thresholds\n",
         "| Rule | CAGR | Δ vs base | Max DD | Worst day | 2000–02 | 2008 | 2020 | 2022 | 1962–89 | 1990–2008 | 2009–26 | Extra trades/yr | Δ, same-close trades |",
         "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|"]

    def row(label, m, b, m0=None, b0=None):
        d0 = "" if m0 is None else f"{100 * ((m0['cagr'] - b0['cagr'])):+.2f} pts"
        return (f"| {label} | {pct(m['cagr'], 2)} | {100 * (m['cagr'] - b['cagr']):+.2f} pts | {pct(m['maxdd'])} | {pct(m['worst_day'])} | "
                f"{pct(m.get('dd_2000-02'), 0)} | {pct(m.get('dd_2008'), 0)} | {pct(m.get('dd_2020'), 0)} | {pct(m.get('dd_2022'), 0)} | "
                f"{pct(m['c_1962–89'])} | {pct(m['c_1990–2008'])} | {pct(m['c_2009–26'])} | {m['trades_py']:.1f} | {d0} |")
    L.append(row("**Base rule (no RSI)**", base, base))
    for key, label, kind, tb, sweep in VARIANTS:
        L.append(row(f"{label}, threshold {tb}", res[(key, tb, 1)], base, res[(key, tb, 0)], base0))
    L.append("\n_Same-close column: before 1990 the index tended to keep moving the same way the next day, so buying a dip "
             "at the signal close did worse than waiting a day; since 2009 the reverse holds (see the boost breakdown below)._")

    # Is the one rule that adds leverage on dips real timing, or just more 3x on average?
    b2 = res[("b2", 10, 1)]
    frac_on = float((base["held"] <= 1).mean())
    x = round(((b2["expo"] - (1 - frac_on) * OFF[0]) / frac_on - 1) / 2, 2)    # always-on 3x share with the same average exposure
    mix = (round(1 - x, 2), x, 0, 0)
    matched = evaluate(p, None, 1, on=mix)
    L += ["\n## Connors boost (RSI2 < 10, above the 200-day): real timing or just more leverage?\n",
          f"The boost is on {100 * float((b2['held'] == BOOST).mean()):.1f}% of days, which raises average S&P exposure from "
          f"{base['expo']:.2f}x to {b2['expo']:.2f}x. Holding {100 * mix[0]:.0f}% SPY + {100 * mix[1]:.0f}% 3x whenever risk-on "
          "gives the same average exposure with no RSI at all.\n",
          "| Book | CAGR | Max DD | Worst day | Sharpe | Avg exposure |", "|---|---|---|---|---|---|"]
    for label, m in (("Base rule, 60% SPY + 40% 3x when risk-on", base),
                     ("Base + Connors boost to 60% 3x", b2),
                     (f"Base rule, {100 * mix[0]:.0f}% SPY + {100 * mix[1]:.0f}% 3x when risk-on (same avg exposure)", matched)):
        L.append(f"| {label} | {pct(m['cagr'], 2)} | {pct(m['maxdd'])} | {pct(m['worst_day'])} | {m['sharpe']:.3f} | {m['expo']:.2f}x |")
    L += [f"\nOf the boost's {100 * (b2['cagr'] - base['cagr']):+.2f} pts, about {100 * (matched['cagr'] - base['cagr']):+.2f} "
          f"comes from simply holding more 3x on average and {100 * (b2['cagr'] - matched['cagr']):+.2f} from the timing.\n",
          "By era (each era backtested on its own; CAGR change vs the base rule):\n",
          "| Era | Next-close trades | Same-close trades |", "|---|---|---|"]
    fn = overlay_plan("boost2", 10)
    for k, a, b in ERAS:
        cells = []
        for lag in (1, 0):
            cells.append(f"{100 * (evaluate(p, fn, lag, start=a, end=b)['cagr'] - evaluate(p, None, lag, start=a, end=b)['cagr']):+.2f} pts")
        L.append(f"| {k} | " + " | ".join(cells) + " |")

    L += ["\n## Threshold sweep (CAGR change vs base, next-close execution)\n",
          "| Rule | " + " | ".join(f"thr {t}" for t in (5, 10, 15, 20, 25, 30, 35, 40)) + " |", "|---|" + "---|" * 8]
    for key, label, kind, tb, sweep in VARIANTS:
        cells = []
        for t in (5, 10, 15, 20, 25, 30, 35, 40):
            cells.append(f"{100 * (res[(key, t, 1)]['cagr'] - base['cagr']):+.2f} / {pct(res[(key, t, 1)]['maxdd'], 0)}" if (key, t, 1) in res else "")
        L.append(f"| {label} | " + " | ".join(cells) + " |")
    L.append("\n_Each cell: CAGR change in points / max drawdown._\n")

    ev = event_study(p)
    L += ["## What the S&P did after oversold readings (average % change; same regime, any day = baseline)\n",
          "| Setup | Period | Episodes | Next 5 days | (baseline) | Next month | (baseline) | Next 3 months | (baseline) | Up after a month |",
          "|---|---|---|---|---|---|---|---|---|---|"]
    for _, r in ev.iterrows():
        L.append(f"| {r.case} | {r.window} | {r.episodes} | {pct(r.f5, 2)} | {pct(r.f5_ref, 2)} | {pct(r.f21, 2)} | {pct(r.f21_ref, 2)} | "
                 f"{pct(r.f63, 1)} | {pct(r.f63_ref, 1)} | {pct(r.hit21, 0)} |")
    open(os.path.join(OUT, "RSI.md"), "w").write("\n".join(L) + "\n")
    print("\n".join(L))


if __name__ == "__main__":
    sys.exit(main())
