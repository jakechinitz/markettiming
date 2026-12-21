"""Exact daily backtest engine.

Portfolio = four sleeves (S&P, 3x daily-reset S&P, 10y Treasuries, T-bills)
plus an optional put overlay. The dashboard's lag-aware composite score and
200-day trend decide a REGIME on each decision date; each regime maps to target
sleeve weights. Trades happen one trading day after the decision.

Regimes (identical to strategy.js scoreToRegime):
    bull      score > 0
    cautious  score <= 0, S&P above its 200-day MA
    defensive score <= 0, below the 200-day MA
    crisis    score <= -2, below the 200-day MA
"""
import math
from dataclasses import dataclass, field
import numpy as np
import pandas as pd

from market import lev_returns

REGIMES = ("bull", "cautious", "defensive", "crisis")
BOOST = 4      # optional fifth book, weights["boost"], used only by custom plan functions (e.g. rsi_study.py)
SLEEVES = ("spy", "lev", "bond", "cash")

# Put implied-vol model (see README "Put pricing" for the calibration and validation):
#   base(T) = sqrt(w*VIX^2 + (1-w)*LR^2),  w = (1-exp(-k*T))/(k*T)   term structure, fitted to real
#                                                                     VIX3M/VIX6M 2008-2026 (rmse 2.3 vol pts)
#   IV(T,m) = base(T) * (A + B * otm / sqrt(T))                      skew, fitted to 1,086 live SPY put quotes
# Checked against Cboe's PPUT protective-put index 1986-2026: simulated 7.3%/yr vs 7.9% real,
# i.e. slightly pessimistic for a put buyer. NOT validated for strikes more than ~25% out of the money.
IV_LR, IV_KAPPA, IV_A, IV_B = 25.0, 1.75, 0.746, 1.475
MIN_HALF_SPREAD = 0.00003      # smallest half bid/ask as a fraction of spot (about 2 cents on SPY)


def put_iv(vix, T, otm, mult=1.0):
    T = max(T, 1 / 365)
    w = (1 - math.exp(-IV_KAPPA * T)) / (IV_KAPPA * T)
    base = math.sqrt(w * vix * vix + (1 - w) * IV_LR * IV_LR) / 100
    return max(0.05, base * (IV_A + IV_B * max(otm, -0.15) / math.sqrt(T))) * mult


def _ncdf(x):
    return 0.5 * (1 + math.erf(x / 1.4142135623730951))


def bs_put(S, K, T, sigma, r=0.0, q=0.02):
    if T <= 0 or sigma <= 0:
        return max(0.0, K - S)
    sq = sigma * math.sqrt(T)
    d1 = (math.log(S / K) + (r - q + 0.5 * sigma * sigma) * T) / sq
    d2 = d1 - sq
    return K * math.exp(-r * T) * _ncdf(-d2) - S * math.exp(-q * T) * _ncdf(-d1)


@dataclass
class PutRule:
    mode: str = "none"          # none | trigger (dashboard rule) | always | riskon (only while in bull/cautious)
    otm: float = 0.175          # strike = spot * (1 - otm)
    tenor_days: int = 182       # calendar days to expiry at purchase
    budget: float = 0.03        # fraction of the portfolio spent per purchase (a CAP when cover > 0)
    cover: float = 0.0          # >0: size by notional instead: puts on cover x the book's S&P exposure
    threshold: float = 0.0      # trigger mode: buy when score <= threshold AND below the 200d MA
    exit: str = "itm"           # itm (dashboard rule: sell once in the money) | expiry | roll
    roll_days: int = 60         # exit='roll': sell and re-buy when fewer days remain
    take_profit: float = 0.0    # >0: sell when the position is worth this multiple of its cost
    spread: float = 0.02        # half bid/ask paid on each option trade, fraction of premium
    iv_mult: float = 1.0        # stress: scale all implied vols
    pricing: str = "surface"    # surface | tool (dashboard's flat VIX*1.25)


@dataclass
class Config:
    weights: dict                       # regime -> (spy, lev, bond, cash)
    puts: PutRule = field(default_factory=PutRule)
    score_col: str = "score"            # score | score_strict
    regime_mode: str = "tool"           # tool | gated (tool, but never 'bull' below the 200d) | trend (200d only) | static
    check: str = "M"                    # how often a regime CHANGE can trigger a trade: M (dashboard) | W | D
    ma_band: float = 0.0                # hysteresis around the 200d MA (0.02 = must cross by 2%) to cut whipsaws
    fast_exit_only: bool = False        # between month-ends only allow moves to a MORE defensive regime
    bond_filter: bool = False           # hold T-bills instead of bonds while bonds are below their own 200d MA
    infl_cap: float = 0.0               # >0: hold T-bills instead of bonds while known CPI inflation exceeds this
    fed_hike: int = 0                   # >0: hold T-bills instead of bonds while fed funds are >0.25pp above their level this many trading days ago
    exec_lag: int = 1                   # trading days between decision and trade (0 = trade at the decision day's close)
    plan_fn: object = None              # optional callable(panel, cfg) -> (plan array, first regime) replacing plan()
    cost_bps: float = 5.0               # per unit of turnover
    leverage: float = 3.0
    start: str = "1990-01-02"
    end: str = None


def trend_below(panel, band=0.0):
    """True while the S&P is below its 200-day MA. With a band the state only
    flips once price is `band` beyond the MA (hysteresis)."""
    sp, ma = panel["sp"].values, panel["ma200"].values
    if band <= 0:
        return sp < ma
    out = np.empty(len(sp), dtype=bool)
    cur = sp[0] < ma[0]
    lo, hi = ma * (1 - band), ma * (1 + band)
    for i in range(len(sp)):
        if sp[i] < lo[i]:
            cur = True
        elif sp[i] > hi[i]:
            cur = False
        out[i] = cur
    return out


def regime_series(panel, score_col="score", mode="tool", band=0.0):
    score = panel[score_col].values
    below = trend_below(panel, band)
    out = np.zeros(len(panel), dtype=np.int8)           # bull
    if mode == "static":
        return out
    if mode == "trend":
        out[below] = 3
        return out
    nonpos = score <= 0
    out[nonpos & ~below] = 1
    out[nonpos & below] = 2
    out[(score <= -2) & below] = 3
    if mode == "gated":                                 # positive score but broken trend: not bullish
        out[~nonpos & below] = 2
    return out


def decision_mask(index, freq):
    if freq == "D":
        return np.ones(len(index), dtype=bool)
    key = index.to_period("M") if freq == "M" else index.to_period("W")
    k = np.asarray(key.astype(str))
    m = np.ones(len(index), dtype=bool)
    m[:-1] = k[:-1] != k[1:]
    m[-1] = False                                       # last partial period: no decision yet
    return m


def bond_ok_series(panel):
    """Bonds are 'ok' while their total-return index is above its own 200-day MA."""
    idx = (1 + panel["ret_bond"].fillna(0)).cumprod()
    return (idx >= idx.rolling(200, min_periods=200).mean()).fillna(True).values


def fed_hiking(panel, lookback):
    """True while the (real-time) fed funds rate is more than 0.25pp above its level `lookback` trading days ago."""
    ff = panel["ff"].ffill()
    return ((ff - ff.shift(lookback)) > 0.0025).fillna(False).values


def plan(panel, cfg):
    """Decisions by day: plan[i] = regime to trade into after day i's close, or -1.
    Month-ends always rebalance to target; other check dates trade only on a regime change."""
    reg = regime_series(panel, cfg.score_col, cfg.regime_mode, cfg.ma_band)
    month_end = decision_mask(panel.index, "M")
    check = decision_mask(panel.index, cfg.check)
    out = np.full(len(panel), -1, dtype=np.int8)
    cur = reg[0]
    for i in range(len(panel)):
        if month_end[i]:
            out[i] = cur = reg[i]
        elif check[i] and reg[i] != cur and (reg[i] > cur or not cfg.fast_exit_only):
            out[i] = cur = reg[i]
    return out, reg[0]


def run(panel, cfg):
    p = panel.loc[cfg.start:cfg.end] if cfg.end else panel.loc[cfg.start:]
    idx = p.index
    n = len(p)
    r = np.column_stack([p["ret_spx"].values, lev_returns(p, cfg.leverage).values,
                         p["ret_bond"].values, p["ret_cash"].values])
    r = np.nan_to_num(r, nan=0.0).tolist()
    S = p["sp"].values.tolist()
    vix = p["vix"].values.tolist()
    rate = (p["ret_cash"].fillna(0).values * 252).tolist()
    score = p[cfg.score_col].values.tolist()
    below = (p["sp"].values < p["ma200"].values).tolist()
    below = trend_below(p, cfg.ma_band).tolist() if cfg.ma_band > 0 else below
    plan_arr, reg0 = cfg.plan_fn(p, cfg) if cfg.plan_fn else plan(p, cfg)
    plan_l = plan_arr.tolist()
    bond_ok = bond_ok_series(p) if cfg.bond_filter else np.ones(n, dtype=bool)
    if cfg.infl_cap > 0:
        bond_ok = bond_ok & ~(p["infl"].fillna(0).values > cfg.infl_cap)
    if cfg.fed_hike > 0:
        bond_ok = bond_ok & ~fed_hiking(p, cfg.fed_hike)
    bond_ok = bond_ok.tolist() if (cfg.bond_filter or cfg.infl_cap > 0 or cfg.fed_hike > 0) else None
    days = (idx - idx[0]).days.values.tolist()
    W = [tuple(cfg.weights[k]) for k in REGIMES] + ([tuple(cfg.weights["boost"])] if "boost" in cfg.weights else [])
    for w in W:
        assert abs(sum(w) - 1) < 1e-9 and min(w) >= -1e-12, "weights must be >=0 and sum to 1: %r" % (w,)
    pr = cfg.puts
    cost = cfg.cost_bps / 1e4

    def target(regime, i):
        w = W[regime]
        if bond_ok is not None and not bond_ok[i]:
            w = (w[0], w[1], 0.0, w[2] + w[3])          # bonds in a downtrend: park in T-bills
        return w

    hold = list(target(reg0, 0))                        # sleeve values, start fully invested at 1.0
    put = None                                          # dict(n, K, exp_day, cost)
    put_val = 0.0
    pending = {}                                        # trade day -> (regime, decision day)
    equity = np.empty(n)
    reg_held = np.empty(n, dtype=np.int8)
    cur = reg0
    stats = dict(trades=0, turnover=0.0, put_buys=0, put_spent=0.0, put_proceeds=0.0, put_spent_frac=0.0)

    def sell_value(i, val, units):
        return max(0.0, val - max(pr.spread * val, MIN_HALF_SPREAD * S[i] * units))

    def iv_now(i, K, T):
        if pr.pricing == "tool":
            return vix[i] / 100 * 1.25 * pr.iv_mult
        return put_iv(vix[i], T, 1 - K / S[i], pr.iv_mult)

    for i in range(n):
        ri = r[i]
        hold[0] *= 1 + ri[0]; hold[1] *= 1 + ri[1]; hold[2] *= 1 + ri[2]; hold[3] *= 1 + ri[3]

        if put is not None:
            T = (put["exp"] - days[i]) / 365.0
            if T <= 0:
                proceeds = put["n"] * max(0.0, put["K"] - S[i])
                hold[3] += proceeds; stats["put_proceeds"] += proceeds
                put = None; put_val = 0.0
            else:
                put_val = put["n"] * bs_put(S[i], put["K"], T, iv_now(i, put["K"], T), rate[i])
                sell = False
                if pr.exit == "itm" and S[i] < put["K"]:
                    sell = True
                if pr.take_profit > 0 and put_val >= pr.take_profit * put["cost"]:
                    sell = True
                if sell:
                    proceeds = sell_value(i, put_val, put["n"])
                    hold[3] += proceeds; stats["put_proceeds"] += proceeds
                    put = None; put_val = 0.0

        total = hold[0] + hold[1] + hold[2] + hold[3] + put_val

        if plan_l[i] >= 0 and i + cfg.exec_lag < n:
            pending[i + cfg.exec_lag] = (plan_l[i], i)

        if i in pending:
            cur, dday = pending.pop(i)
            # roll: sell an ageing put on a trade day so it can be replaced below
            if put is not None and pr.exit == "roll" and (put["exp"] - days[i]) < pr.roll_days:
                proceeds = sell_value(i, put_val, put["n"])
                hold[3] += proceeds; stats["put_proceeds"] += proceeds
                put = None; put_val = 0.0
            # risk-on hedge: no longer needed once the book has moved to defensive assets
            if put is not None and pr.mode == "riskon" and cur in (2, 3):
                proceeds = sell_value(i, put_val, put["n"])
                hold[3] += proceeds; stats["put_proceeds"] += proceeds
                put = None; put_val = 0.0
            assets = hold[0] + hold[1] + hold[2] + hold[3]
            want_put = False
            if put is None and pr.mode != "none":
                if pr.mode == "always":
                    want_put = True
                elif pr.mode == "riskon":
                    want_put = cur <= 1 or cur == BOOST
                else:
                    want_put = score[i] <= pr.threshold and below[i]
            premium = 0.0
            if want_put:
                K = S[i] * (1 - pr.otm)
                T = pr.tenor_days / 365.0
                mid = bs_put(S[i], K, T, iv_now(i, K, T), rate[i])
                px = mid + max(pr.spread * mid, MIN_HALF_SPREAD * S[i])
                if mid > 0:
                    cap = pr.budget * (assets + put_val) if pr.budget > 0 else float("inf")
                    if pr.cover > 0:                      # hedge a multiple of the S&P-equivalent exposure
                        wt = target(cur, dday)
                        units = pr.cover * assets * (wt[0] + cfg.leverage * wt[1]) / S[i]
                        premium = min(units * px, cap)
                    else:
                        premium = cap
                    units = premium / px
                    if units > 0:
                        put = dict(n=units, K=K, exp=days[i] + pr.tenor_days, cost=premium)
                        put_val = units * mid
                        stats["put_buys"] += 1; stats["put_spent"] += premium
                        stats["put_spent_frac"] += premium / (assets + put_val)
            assets -= premium
            tgt = target(cur, dday)
            new = [assets * w for w in tgt]
            turn = sum(abs(a - b) for a, b in zip(new, hold)) / max(assets, 1e-12)
            fee = turn * cost * assets
            scale = (assets - fee) / assets
            hold = [x * scale for x in new]
            stats["trades"] += 1; stats["turnover"] += turn
            total = sum(hold) + put_val

        equity[i] = total
        reg_held[i] = cur

    eq = pd.Series(equity, index=idx)
    return eq, pd.Series(reg_held, index=idx), stats


CRASHES = {
    "1973-74": ("1973-01-01", "1974-12-31"), "1987": ("1987-08-01", "1987-12-31"),
    "2000-02": ("2000-03-01", "2002-12-31"), "2008": ("2007-10-01", "2009-03-31"),
    "2020": ("2020-02-01", "2020-04-30"), "2022": ("2022-01-01", "2022-12-31"),
}


def metrics(eq, cash_ret=None):
    ret = eq.pct_change().dropna()
    yrs = len(ret) / 252
    cagr = (eq.iloc[-1] / eq.iloc[0]) ** (1 / yrs) - 1
    vol = ret.std() * math.sqrt(252)
    dd = eq / eq.cummax() - 1
    ex = ret - (cash_ret.reindex(ret.index).fillna(0) if cash_ret is not None else 0)
    sharpe = ex.mean() / ret.std() * math.sqrt(252) if ret.std() > 0 else float("nan")
    ann = eq.resample("YE").last().pct_change().dropna()
    roll12 = eq.pct_change(252).dropna()
    out = dict(cagr=cagr, vol=vol, maxdd=dd.min(), sharpe=sharpe, calmar=cagr / abs(dd.min()) if dd.min() < 0 else float("nan"),
               ulcer=math.sqrt((dd ** 2).mean()), worst_year=ann.min() if len(ann) else float("nan"),
               worst_12m=roll12.min() if len(roll12) else float("nan"), worst_day=ret.min(),
               pct_underwater_10=(dd < -0.10).mean(), final=eq.iloc[-1] / eq.iloc[0])
    for name, (a, b) in CRASHES.items():
        w = eq.loc[a:b]
        if len(w) > 20 and eq.index[0] <= pd.Timestamp(a):
            out["dd_" + name] = (w / w.cummax() - 1).min()
    return out


TOOL_BASE = {"bull": (1, 0, 0, 0), "cautious": (0.8, 0, 0, 0.2), "defensive": (0.6, 0, 0, 0.4), "crisis": (0.4, 0, 0, 0.6)}
