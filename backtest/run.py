#!/usr/bin/env python3
"""Backtest one allocation policy driven by the dashboard's timing signal.

Weights are SPY,3X,BOND,CASH fractions (must sum to 1). "On" = risk-on regimes
(bull + cautious), "off" = defensive + crisis. Give --bull/--cautious/--defensive/
--crisis instead for a full four-regime map.

Examples
  python run.py --on 1,0,0,0 --off 0,0,1,0                       # SPY when on, Treasuries when off
  python run.py --on .4,.6,0,0 --off 0,0,1,0                     # max allowed 3x (60%)
  python run.py --on .6,.4,0,0 --off 0,0,1,0 --puts riskon --put-otm .2 --put-cover .5
  python run.py --on .8,.2,0,0 --off 0,0,1,0 --infl-cap .04 --start 2000-01-01 --plot out
"""
import argparse, os, sys
import pandas as pd

from market import build_panel
from engine import Config, PutRule, REGIMES, run, metrics, regime_series

MAX_3X = 0.60   # owner's hard rule: never more than 60% of the book in the 3x fund


def weights(s):
    w = tuple(float(x) for x in s.split(","))
    if len(w) != 4 or abs(sum(w) - 1) > 1e-6 or min(w) < 0:
        raise argparse.ArgumentTypeError("need 4 non-negative weights SPY,3X,BOND,CASH summing to 1: %r" % s)
    if w[1] > MAX_3X + 1e-9:
        raise argparse.ArgumentTypeError("3x weight %.0f%% exceeds the 60%% cap" % (100 * w[1]))
    return w


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--on", type=weights, help="weights in bull + cautious regimes")
    ap.add_argument("--off", type=weights, help="weights in defensive + crisis regimes")
    for r in REGIMES:
        ap.add_argument("--" + r, type=weights, help="weights in the %s regime (overrides --on/--off)" % r)
    ap.add_argument("--regime-mode", default="tool", choices=["tool", "gated", "trend", "static"])
    ap.add_argument("--check", default="M", choices=["M", "W", "D"], help="how often a regime change can trade (default month-end)")
    ap.add_argument("--infl-cap", type=float, default=0.0, help="use T-bills instead of bonds while known CPI inflation > this (e.g. 0.04)")
    ap.add_argument("--fed-hike", type=int, default=0, metavar="DAYS",
                    help="use T-bills instead of bonds while fed funds rose >0.25pp over this many trading days (e.g. 126)")
    ap.add_argument("--puts", default="none", choices=["none", "trigger", "always", "riskon"])
    ap.add_argument("--put-otm", type=float, default=0.20)
    ap.add_argument("--put-tenor", type=int, default=182, help="days to expiry at purchase")
    ap.add_argument("--put-cover", type=float, default=0.5, help="puts on this multiple of S&P-equivalent exposure (0 = use --put-budget)")
    ap.add_argument("--put-budget", type=float, default=None,
                    help="fraction of book per purchase; with --put-cover > 0 it is an optional cap (default: none)")
    ap.add_argument("--put-exit", default="expiry", choices=["expiry", "itm", "roll"])
    ap.add_argument("--put-threshold", type=float, default=0.0, help="trigger mode: buy when score <= this and below the 200d")
    ap.add_argument("--iv-mult", type=float, default=1.0, help="stress: scale option implied vols")
    ap.add_argument("--cost-bps", type=float, default=5.0)
    ap.add_argument("--start", default="1962-02-01")
    ap.add_argument("--end", default=None)
    ap.add_argument("--plot", metavar="DIR", help="write equity.csv and chart.png to DIR")
    a = ap.parse_args(argv)

    w = {}
    for r in REGIMES:
        w[r] = getattr(a, r) or (a.on if r in ("bull", "cautious") else a.off)
        if w[r] is None:
            ap.error("give --on and --off, or all four regime weights")
    puts = PutRule(mode=a.puts, otm=a.put_otm, tenor_days=a.put_tenor, cover=a.put_cover,
                   budget=(a.put_budget if a.put_budget is not None else (0.0 if a.put_cover > 0 else 0.03)), exit=a.put_exit,
                   threshold=a.put_threshold, iv_mult=a.iv_mult)
    cfg = Config(weights=w, puts=puts, regime_mode=a.regime_mode, check=a.check, infl_cap=a.infl_cap, fed_hike=a.fed_hike,
                 cost_bps=a.cost_bps, start=a.start, end=a.end)

    p = build_panel()
    eq, held, st = run(p, cfg)
    spy = Config(weights={r: (1, 0, 0, 0) for r in REGIMES}, regime_mode="static", start=a.start, end=a.end)
    bh, _, _ = run(p, spy)
    m, mb = metrics(eq, p["ret_cash"]), metrics(bh, p["ret_cash"])

    print("Period %s -> %s (%.1f years)" % (eq.index[0].date(), eq.index[-1].date(), (eq.index[-1] - eq.index[0]).days / 365.25))
    rows = [("CAGR", "cagr", "%.2f%%"), ("Volatility", "vol", "%.1f%%"), ("Max drawdown", "maxdd", "%.1f%%"),
            ("Sharpe (vs T-bills)", "sharpe", "%.2f"), ("Worst day", "worst_day", "%.1f%%"), ("Worst 12 months", "worst_12m", "%.1f%%"),
            ("Worst calendar year", "worst_year", "%.1f%%"), ("Growth of $1", "final", "%.1f")]
    print("%-22s %12s %12s" % ("", "strategy", "S&P B&H"))
    for label, k, f in rows:
        scale = 1 if k in ("sharpe", "final") else 100
        print("%-22s %12s %12s" % (label, f % (scale * m[k]), f % (scale * mb[k])))
    crash = [k for k in m if k.startswith("dd_")]
    if crash:
        print("\nDrawdown in each crash:")
        for k in crash:
            print("  %-9s strategy %6.1f%%   S&P %6.1f%%" % (k[3:], 100 * m[k], 100 * mb.get(k, float("nan"))))
    yrs = (eq.index[-1] - eq.index[0]).days / 365.25
    print("\nRebalances %d, turnover %.1fx/yr" % (st["trades"], st["turnover"] / yrs), end="")
    if a.puts != "none":
        print("\nPuts: %d purchases, premium %.2f%% of the book per year on average, payoffs returned %.0f%% of premium paid"
              % (st["put_buys"], 100 * st["put_spent_frac"] / yrs, 100 * st["put_proceeds"] / max(st["put_spent"], 1e-12)), end="")
    print()

    reg_now = regime_series(p, cfg.score_col, cfg.regime_mode)[-1]
    last = p.iloc[-1]
    tgt = w[REGIMES[reg_now]]
    print("\nLatest data %s: score %+.1f, S&P %s its 200-day MA -> regime '%s'"
          % (p.index[-1].date(), last["score"], "above" if last["sp"] >= last["ma200"] else "BELOW", REGIMES[reg_now]))
    print("Target at the next month-end: %s" % ", ".join("%s %.0f%%" % (n, 100 * x) for n, x in zip(("SPY", "3x", "10y Treasuries", "T-bills"), tgt) if x > 0))

    if a.plot:
        os.makedirs(a.plot, exist_ok=True)
        pd.DataFrame({"strategy": eq / eq.iloc[0], "sp500": bh / bh.iloc[0], "regime": held.map(dict(enumerate(REGIMES)))}).to_csv(os.path.join(a.plot, "equity.csv"))
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        fig, ax = plt.subplots(2, 1, figsize=(11, 7), sharex=True, gridspec_kw=dict(height_ratios=[3, 1.3]))
        ax[0].semilogy(eq.index, eq / eq.iloc[0], label="strategy", color="#2a6fdb", lw=1.4)
        ax[0].semilogy(bh.index, bh / bh.iloc[0], label="S&P 500 total return", color="#888", lw=1.1)
        ax[0].set_ylabel("growth of $1 (log)"); ax[0].legend(frameon=False); ax[0].grid(alpha=.25)
        ax[1].fill_between(eq.index, 100 * (eq / eq.cummax() - 1), 0, color="#2a6fdb", alpha=.45, lw=0, label="strategy")
        ax[1].plot(bh.index, 100 * (bh / bh.cummax() - 1), color="#888", lw=.8, label="S&P 500")
        ax[1].set_ylabel("drawdown %"); ax[1].grid(alpha=.25); ax[1].legend(frameon=False, loc="lower left")
        fig.tight_layout(); fig.savefig(os.path.join(a.plot, "chart.png"), dpi=130)
        print("wrote %s/equity.csv and chart.png" % a.plot)


if __name__ == "__main__":
    sys.exit(main())
