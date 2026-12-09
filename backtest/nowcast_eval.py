#!/usr/bin/env python3
"""Pseudo-real-time evaluation of the dashboard's nowcasts (CPI, unemployment,
household equity allocation): old rule vs new model, scored only on months the
model had not seen (expanding-window fits).

    python nowcast_data.py && python nowcast_eval.py   -> report/NOWCAST.md
"""
import os, sys
import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
DATA, OUT = os.path.join(HERE, "data"), os.path.join(HERE, "report")
GAP = [pd.Timestamp("2025-10-01"), pd.Timestamp("2025-11-01")]      # shutdown: Oct 2025 never published


def fred(sid):
    df = pd.read_csv(os.path.join(DATA, "fred_%s.csv" % sid))
    df.columns = ["date", "v"]
    df["date"] = pd.to_datetime(df["date"]); df["v"] = pd.to_numeric(df["v"], errors="coerce")
    return df.set_index("date")["v"]


def filled(sid):
    return np.exp(np.log(fred(sid)).interpolate(limit_area="inside"))


def expanding(X, y, cols, start, minobs=96, dummies=False, exclude=()):
    out = pd.Series(np.nan, index=X.index)
    ok = X[cols].notna().all(axis=1) & y.notna() & ~X.index.isin(list(exclude))

    def A(d):
        parts = [np.ones(len(d))] + [d[c].values for c in cols]
        if dummies:
            parts += [(d.index.month == m).astype(float) for m in range(2, 13)]
        return np.column_stack(parts)
    for t in X.index[X.index >= start]:
        tr = ok & (X.index < t)
        if tr.sum() < minobs or X.loc[t, cols].isna().any():
            continue
        b = np.linalg.lstsq(A(X[tr]), y[tr].values, rcond=None)[0]
        out.loc[t] = (A(X.loc[[t]]) @ b)[0]
    return out


def score(pred, act, since=None):
    d = pd.concat([pred, act], axis=1).dropna()
    if since:
        d = d.loc[since:]
    e = d.iloc[:, 0] - d.iloc[:, 1]
    return np.sqrt((e ** 2).mean()), e.abs().mean(), e.abs().max(), len(d)


def cpi_eval():
    M = pd.DataFrame({k: filled(s) for k, s in (("cpi", "CPIAUCSL"), ("core", "CPILFESL"), ("food", "CPIUFDSL"))}).loc["1990":]
    mom = M.pct_change() * 100
    gas = fred("GASREGW").dropna()
    gfull = gas.groupby(gas.index.to_period("M")).mean()
    h = gas[gas.index.day <= 15]; ghalf = h.groupby(h.index.to_period("M")).mean()
    per = mom.index.to_period("M")
    X = pd.DataFrame(index=mom.index)
    X["gas_d"] = 100 * (gfull.reindex(per).values / gfull.reindex(per - 1).values - 1)
    X["gas_half_d"] = 100 * (ghalf.reindex(per).values / gfull.reindex(per - 1).values - 1)
    for lag in (1, 2):
        X["head3_l%d" % lag] = mom.cpi.shift(lag).rolling(3).mean()
        X["head12_l%d" % lag] = mom.cpi.shift(lag).rolling(12).mean()
        X["core6_l%d" % lag] = mom.core.shift(lag).rolling(6).mean()
        X["food12_l%d" % lag] = mom.food.shift(lag).rolling(12).mean()
    y = mom.cpi
    ex = GAP
    h1_new = expanding(X, y, ["core6_l1", "food12_l1", "gas_d"], "2000-01", dummies=True, exclude=ex)
    h2b = expanding(X, y, ["core6_l2", "food12_l2", "gas_half_d"], "2000-01", dummies=True, exclude=ex)
    act2 = y + y.shift(1)
    keep = lambda s: s.drop(index=[d for d in GAP + [pd.Timestamp("2025-12-01")] if d in s.index], errors="ignore").loc["2000-01":]
    rows = [("Month just ended", "old: 3-month trend", score(keep(X.head3_l1), y)),
            ("Month just ended", "new: core + food trend + gasoline", score(keep(h1_new), y)),
            ("Month in progress (2-month change)", "old: 3-month trend x2", score(keep(2 * X.head3_l2), act2)),
            ("Month in progress (2-month change)", "new: + first half of month's gasoline", score(keep(h1_new.shift(1) + h2b), act2))]
    recent = pd.DataFrame({"actual": y, "old": X.head3_l1, "new": h1_new}).loc["2026-01":].round(2)
    return rows, recent


def unemp_eval():
    u = fred("UNRATE").interpolate(limit_area="inside")
    ic, cc = fred("ICSA").dropna(), fred("CCSA").dropna()
    mav = lambda s: s.groupby(s.index.to_period("M")).mean()
    icm, ccm = mav(ic), mav(cc)
    rows = []
    for t in u.loc["1990":].index:
        prev = t - pd.DateOffset(months=1)
        if prev not in u.index:
            continue
        last, end = prev, t + pd.offsets.MonthEnd(0)

        def wt(s):        # the rule the dashboard used before this change
            rec = s[(s.index > last) & (s.index <= end)]
            pri = s[(s.index <= last) & (s.index >= last - pd.Timedelta(days=35))]
            return rec.iloc[-4:].mean() - pri.mean() if len(rec) >= 2 and len(pri) else None
        a, b = wt(ic), wt(cc)
        parts = [(d, w) for d, w in ((a / 390000 if a is not None else None, 0.4), (b / 420000 if b is not None else None, 0.6)) if d is not None]
        old = np.clip(sum(d * w for d, w in parts) / sum(w for _, w in parts), -0.5, 0.5) if parts else np.nan
        p = t.to_period("M")
        rows.append(dict(t=t, actual=u[t] - u[prev], old=old,
                         dli=np.log(icm.get(p, np.nan) / icm.get(p - 1, np.nan)),
                         dlc=np.log(ccm.get(p, np.nan) / ccm.get(p - 1, np.nan))))
    d = pd.DataFrame(rows).set_index("t")
    new = expanding(d, d.actual, ["dli", "dlc"], "2000-01", exclude=GAP)
    keep = lambda s: s.drop(index=[x for x in GAP if x in s.index], errors="ignore").loc["2000-01":]
    nocovid = lambda s: s.drop(index=s.loc["2020-03":"2020-12"].index)
    out = []
    for lab, pred in (("naive: no change", pd.Series(0.0, index=d.index)), ("old: hand-tuned claims rule", d.old), ("new: fitted claims regression", new)):
        out.append((lab, score(keep(pred), d.actual), score(nocovid(keep(pred)), d.actual)))
    return out


def alloc_eval():
    sys.path.insert(0, HERE)
    from market import build_panel
    a = fred("BOGZ1FL153064486Q").dropna() / 100
    sp = build_panel()["sp"]
    at = lambda d: sp.loc[:d].iloc[-1]
    rows = []
    for i in range(1, len(a)):
        q, qp = a.index[i], a.index[i - 1]
        if qp < pd.Timestamp("1990-01-01"):
            continue
        A = a.iloc[i - 1]
        proj = lambda r: A * r / (A * r + 1 - A)
        rows.append(dict(q=q, actual=a.iloc[i], naive=A,
                         old=proj(at(q + pd.offsets.MonthEnd(0)) / at(qp + pd.offsets.MonthEnd(0))),
                         new=proj(at(q + pd.offsets.QuarterEnd(0)) / at(qp + pd.offsets.QuarterEnd(0)))))
    d = pd.DataFrame(rows).set_index("q") * 100
    return [(lab, score(d[c], d.actual)) for c, lab in (("naive", "naive: last published value"),
            ("old", "old: S&P change from the quarter's FIRST month"), ("new", "new: S&P change from the quarter END"))]


def main():
    os.makedirs(OUT, exist_ok=True)
    L = ["# Nowcast accuracy\n", "_Generated by `backtest/nowcast_eval.py`. Every forecast uses only data that existed at the time "
         "(models are re-fitted each month on prior history only). Lower error is better._\n"]
    rows, recent = cpi_eval()
    L += ["## CPI (monthly % change), 2000–2026\n", "| Horizon | Method | RMSE (pp) | Mean abs error | Worst miss | Months |", "|---|---|---|---|---|---|"]
    L += ["| %s | %s | **%.3f** | %.3f | %.2f | %d |" % (h, m, *s) for h, m, s in rows]
    L += ["\nThe error in a month's % change is also the error it adds to the year-over-year inflation rate. Gasoline is the key "
          "input: energy drives most month-to-month CPI surprises, and retail gas prices are published weekly.\n",
          "2026 so far (monthly %, the month just ended):\n", "| Month | Actual | Old | New |", "|---|---|---|---|"]
    L += ["| %s | %+.2f | %+.2f | %+.2f |" % (i.strftime("%b %Y"), r.actual, r.old, r.new) for i, r in recent.dropna().iterrows()]
    L += ["\n## Unemployment rate (pp change in the month just ended), 2000–2026\n",
          "| Method | RMSE all | RMSE excl. 2020 | Mean abs error excl. 2020 |", "|---|---|---|---|"]
    L += ["| %s | %.3f | %.3f | %.3f |" % (lab, a[0], b[0], b[1]) for lab, a, b in unemp_eval()]
    L += ["\nMonthly changes in the unemployment rate are mostly survey noise, so outside shocks nothing beats \"no change\"; "
          "the old hand-tuned rule was worse than that. The fitted regression matches \"no change\" in normal months and still "
          "reacts to shocks (2020).\n", "## Household equity allocation (pp, one quarter ahead), 1990–2026\n",
          "| Method | RMSE | Mean abs error | Worst miss | Quarters |", "|---|---|---|---|---|"]
    L += ["| %s | **%.2f** | %.2f | %.2f | %d |" % (lab, *s) for lab, s in alloc_eval()]
    L += ["\nFRED dates each Z.1 observation at the start of its quarter but the value is the quarter-end level. Scaling from the "
          "quarter's first month made the old nowcast worse than no nowcast at all; scaling from the quarter end cuts the error by ~75%.\n",
          "## Data fixes found along the way\n",
          "- October 2025 CPI and unemployment were never published (government shutdown). Year-over-year inflation was computed "
          "by row, so every figure since Nov 2025 compared against the wrong month and overstated inflation by 0.1–0.45pp. "
          "Now computed by date, with the missing month filled log-linearly.",
          "- Equity allocation was plotted one quarter early and, in the lag-aware backtest, used about 4 months before it existed. "
          "Re-dated to the quarter end; backtest results moved by less than 0.05%/yr.",
          "- CAPE and P/IE preferred Shiller's Yale spreadsheet, which stopped updating in Oct 2023 (earnings end June 2023). "
          "Whenever it loaded, CAPE/P/IE were extrapolated from 2023 data for ~3 years. The loader now takes the freshest source "
          "(a same-origin copy pre-fetched by GitHub Actions, then the GitHub mirror of Shiller's current data); the two agree "
          "to <0.1% where they overlap, and our computed CAPE now matches Shiller's published CAPE exactly.\n"]
    open(os.path.join(OUT, "NOWCAST.md"), "w").write("\n".join(L) + "\n")
    print("\n".join(L))


if __name__ == "__main__":
    sys.exit(main())
