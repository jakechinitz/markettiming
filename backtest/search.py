"""Fast vectorised search over regime -> allocation maps.

Each regime (bull / cautious / defensive / crisis) is assigned one portfolio
from a menu of S&P / 3x / bond / cash mixes (3x capped). For the search the
menu portfolios are treated as rebalanced daily and trading costs are ignored;
anything interesting is then re-run through the exact engine (engine.run),
which rebalances monthly, charges costs and can add puts.

Constraint: effective equity exposure (S&P + 3 * 3x) may not INCREASE as the
regime gets worse. This rules out nonsense fits like "lever up in a crisis".
"""
import itertools
import numpy as np
import pandas as pd

from market import lev_returns
from engine import REGIMES, Config, plan, bond_ok_series, fed_hiking

WINDOWS = {"1962-89": ("1962-02-01", "1989-12-31"), "1990-08": ("1990-01-01", "2008-12-31"), "2009-26": ("2009-01-01", None)}


def menu(step=0.2, lev_cap=0.6):
    k = int(round(1 / step))
    out = []
    for a, b, c in itertools.product(range(k + 1), repeat=3):
        d = k - a - b - c
        if d < 0 or b * step > lev_cap + 1e-9:
            continue
        out.append((a * step, b * step, c * step, d * step))
    return np.round(np.array(out), 6)


def held_regime(panel, cfg):
    """Regime (and bond-ok flag) in force for each day's return, from the engine's own plan."""
    pl, reg0 = plan(panel, cfg)
    bok = bond_ok_series(panel) if cfg.bond_filter else np.ones(len(panel), dtype=bool)
    if cfg.infl_cap > 0:
        bok = bok & ~(panel["infl"].fillna(0).values > cfg.infl_cap)
    if cfg.fed_hike > 0:
        bok = bok & ~fed_hiking(panel, cfg.fed_hike)
    held = np.empty(len(panel), dtype=np.int8)
    held_bok = np.empty(len(panel), dtype=bool)
    cur, cur_b = reg0, bok[0]
    pend = {}
    for i in range(len(panel)):
        held[i] = cur; held_bok[i] = cur_b      # today's return is earned on yesterday's holdings
        if i in pend:
            cur, cur_b = pend.pop(i)
        if pl[i] >= 0:
            pend[i + cfg.exec_lag] = (pl[i], bok[i])
    return held, held_bok


def search(panel, cfg=None, start="1962-02-01", end=None, step=0.2, lev_cap=0.6, chunk=4096, verbose=True, regimes_used=4):
    """cfg supplies the timing mechanics (weights in it are ignored)."""
    cfg = cfg or Config(weights={})
    leverage = cfg.leverage
    p = panel.loc[start:end] if end else panel.loc[start:]
    R = np.column_stack([p["ret_spx"].values, lev_returns(p, leverage).values, p["ret_bond"].values, p["ret_cash"].values])
    R = np.nan_to_num(R)
    held, held_bok = held_regime(p, cfg)
    R[:, 2] = np.where(held_bok, R[:, 2], R[:, 3])           # bond filter: T-bills while bonds trend down
    M = menu(step, lev_cap)
    port = np.log1p(M @ R.T).astype(np.float32)             # (n_menu, n_days) daily-rebalanced log returns
    L = [port * (held == r) for r in range(4)]              # per-regime masked log returns
    expo = M[:, 0] + leverage * M[:, 1]

    idx = np.arange(len(M))
    if regimes_used == 2:        # trend-only style: one risk-on and one risk-off portfolio
        combos = [(a, a, d, d) for a in idx for d in idx if expo[d] <= expo[a] + 1e-9]
    else:
        combos = [(a, b, c, d) for a in idx for b in idx if expo[b] <= expo[a] + 1e-9
                  for c in idx if expo[c] <= expo[b] + 1e-9 for d in idx if expo[d] <= expo[c] + 1e-9]
    combos = np.array(combos, dtype=np.int16)
    if verbose:
        print("menu %d portfolios, %d monotone combos, %d days" % (len(M), len(combos), len(p)))

    dates = p.index
    bounds = {}
    for name, (a, b) in WINDOWS.items():
        lo = dates.searchsorted(pd.Timestamp(a))
        hi = dates.searchsorted(pd.Timestamp(b)) if b else len(dates)
        if hi - lo > 252:
            bounds[name] = (lo, hi)

    n = len(p)
    res = {"cagr": np.empty(len(combos), np.float32), "maxdd": np.empty(len(combos), np.float32)}
    for w in bounds:
        res["cagr_" + w] = np.empty(len(combos), np.float32)
        res["dd_" + w] = np.empty(len(combos), np.float32)
    for s in range(0, len(combos), chunk):
        c = combos[s:s + chunk]
        lr = L[0][c[:, 0]] + L[1][c[:, 1]] + L[2][c[:, 2]] + L[3][c[:, 3]]
        cum = np.cumsum(lr, axis=1, dtype=np.float32)
        res["cagr"][s:s + chunk] = np.expm1(cum[:, -1] * (252.0 / n))
        res["maxdd"][s:s + chunk] = np.expm1((cum - np.maximum.accumulate(cum, axis=1)).min(axis=1))
        for w, (lo, hi) in bounds.items():
            seg = cum[:, lo:hi]
            base = cum[:, lo - 1] if lo > 0 else 0.0
            res["cagr_" + w][s:s + chunk] = np.expm1((seg[:, -1] - base) * (252.0 / (hi - lo)))
            res["dd_" + w][s:s + chunk] = np.expm1((seg - np.maximum.accumulate(seg, axis=1)).min(axis=1))
    df = pd.DataFrame(res)
    for j, r in enumerate(REGIMES):
        df[r] = combos[:, j]
    return df, M


def pareto(df, x="maxdd", y="cagr"):
    """Rows not dominated on (higher y, shallower drawdown x)."""
    d = df.sort_values([y, x], ascending=[False, False])
    best = -np.inf
    keep = []
    for i, v in zip(d.index, d[x].values):
        if v > best + 1e-9:
            keep.append(i); best = v
    return df.loc[keep].sort_values(x, ascending=False)


def fmt_port(w):
    names = ("SPY", "3x", "Bond", "Cash")
    return "+".join("%d%s" % (round(100 * v), n) for v, n in zip(w, names) if v > 1e-9)
