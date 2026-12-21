"""Builds the daily panel the engine runs on, and validates the simulated
instruments against real funds.

Everything is a DAILY SIMPLE RETURN series aligned to S&P 500 trading days:

  ret_spx    S&P 500 total return. ^SP500TR from 1988; before that the price
             index plus Shiller's dividend yield accrued daily.
  ret_lev(k) k-times daily-reset leveraged S&P fund:
                 k*ret_spx - (k-1)*(fed_funds + spread)/252 - expense/252
             (how UPRO/SSO actually behave; spread+expense calibrated to them).
  ret_bond   10-year constant-maturity Treasury total return rebuilt from the
             ^TNX yield (carry + repricing of a par bond). 1962+.
  ret_cash   13-week T-bill (^IRX), fed funds where missing.
  vix        ^VIX from 1990; before that a realized-vol proxy fitted on 1990+
             (only used to PRICE puts pre-1990; the VIX *signal* is simply
             absent before 1990, exactly as in the dashboard).
"""
import json, os
import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "data")

LEV_EXPENSE = 0.0091   # UPRO expense ratio
LEV_SPREAD = 0.0075    # financing spread over fed funds on the swaps; set so the simulated 3x matches UPRO's realized return


def _yahoo(sym, col="adjclose"):
    df = pd.read_csv(os.path.join(DATA, "yahoo_%s.csv" % sym), parse_dates=["date"]).set_index("date")
    return df[col][~df.index.duplicated()]


def _par_bond_return(y_prev, y_now, years=10.0):
    """One-day total return of a par bond bought yesterday at yield y_prev."""
    c, y, n = y_prev, y_now, 2 * years
    with np.errstate(divide="ignore", invalid="ignore"):
        disc = (1 + y / 2) ** (-n)
        price = np.where(np.abs(y) < 1e-9, 1 + c * years, (c / y) * (1 - disc) + disc)
    return price - 1 + y_prev / 252


def build_panel():
    sig = pd.read_csv(os.path.join(DATA, "signals.csv"), parse_dates=["date"]).set_index("date")
    aux = json.load(open(os.path.join(DATA, "aux.json")))
    idx = sig.index

    # --- S&P 500 total return -------------------------------------------------
    px = sig["sp"]
    tr = _yahoo("SP500TR").reindex(idx)
    sh = pd.DataFrame(aux["shiller"], columns=["date", "p", "d"])
    sh["date"] = pd.to_datetime(sh["date"])
    dy = (sh.set_index("date")["d"] / sh.set_index("date")["p"]).reindex(idx, method="ffill")
    ret_px = px.pct_change()
    ret_spx = tr.pct_change()
    pre = ret_spx.isna()
    ret_spx[pre] = ret_px[pre] + dy[pre] / 252

    # --- rates ---------------------------------------------------------------
    dff = pd.Series({pd.Timestamp(d): v for d, v in aux["dff"]}).reindex(idx, method="ffill") / 100
    irx = (_yahoo("IRX", "close") / 100).reindex(idx, method="ffill")
    cash_rate = irx.fillna(dff)
    ret_cash = cash_rate.shift(1) / 252

    tnx = (_yahoo("TNX", "close") / 100).reindex(idx, method="ffill")
    ret_bond = pd.Series(_par_bond_return(tnx.shift(1).values, tnx.values), index=idx)

    # --- VIX (real 1990+, realized-vol proxy before) ---------------------------
    vix = pd.Series({pd.Timestamp(d): v for d, v in aux["vix"]}).reindex(idx, method="ffill")
    rv21 = ret_px.rolling(21).std() * np.sqrt(252) * 100
    rv63 = ret_px.rolling(63).std() * np.sqrt(252) * 100
    fit = pd.DataFrame({"v": vix, "a": rv21, "b": rv63}).dropna()
    X = np.column_stack([np.ones(len(fit)), fit["a"], fit["b"]])
    beta = np.linalg.lstsq(X, fit["v"].values, rcond=None)[0]
    proxy = beta[0] + beta[1] * rv21 + beta[2] * rv63
    vix_real = vix.notna()
    vix = vix.fillna(proxy)

    # CPI year-over-year inflation as an investor would have known it (2-month publication lag)
    cpi = pd.Series({pd.Timestamp(d): v for d, v in aux.get("cpi", [])}).sort_index()
    cpi = cpi.asfreq("MS")                                   # one row per month: a missing print (Oct 2025) becomes NaN
    cpi = np.exp(np.log(cpi).interpolate(limit_area="inside"))   # ...and is filled log-linearly
    infl = (cpi / cpi.shift(12) - 1)                         # year-over-year by DATE, not by row
    # ...and on the real release calendar: month M's CPI comes out in the middle of month M+1 (the 20th is used here,
    # later than BLS has published in recent decades), so a month-end decision knows the prior month's figure
    infl_pub = infl.copy()
    infl_pub.index = infl_pub.index + pd.DateOffset(months=1, days=19)
    infl_pub = infl_pub.reindex(idx, method="ffill")
    infl.index = infl.index + pd.DateOffset(months=2)
    infl = infl.reindex(idx, method="ffill")

    panel = pd.DataFrame({
        "sp": px, "ma200": sig["ma200"],
        "ret_spx": ret_spx, "ret_bond": ret_bond, "ret_cash": ret_cash,
        "ff": dff.shift(1), "vix": vix, "vix_real": vix_real,
        "score": sig["score"], "score_strict": sig["score_strict"], "trend": sig["trend"],
        "score_val30": sig.get("score_val30"), "score_val30a": sig.get("score_val30a"),
        "infl": infl, "infl_pub": infl_pub,
    })
    panel.attrs["vix_proxy_beta"] = beta.tolist()
    return panel


def lev_returns(panel, k, spread=LEV_SPREAD, expense=LEV_EXPENSE):
    """Daily return of a k-times daily-reset leveraged S&P fund."""
    return k * panel["ret_spx"] - (k - 1) * (panel["ff"] + spread) / 252 - expense / 252


def _cagr(r):
    r = r.dropna()
    return (1 + r).prod() ** (252 / len(r)) - 1


def validate(panel):
    """Compare each simulated series with a real fund over their common history."""
    rows = []

    def cmp(name, sim, real_sym):
        real = _yahoo(real_sym).pct_change()
        j = pd.concat([sim, real], axis=1, keys=["sim", "real"]).dropna()
        j = j.iloc[5:]
        te = (j["sim"] - j["real"]).std() * np.sqrt(252)
        rows.append((name, real_sym, j.index[0].date(), len(j), _cagr(j["sim"]), _cagr(j["real"]),
                     j["sim"].corr(j["real"]), te))

    cmp("S&P total return", panel["ret_spx"], "SPY")
    cmp("3x daily (sim)", lev_returns(panel, 3), "UPRO")
    cmp("2x daily (sim)", lev_returns(panel, 2, expense=0.0089), "SSO")
    cmp("10y Treasury (sim)", panel["ret_bond"], "IEF")
    cmp("10y Treasury (sim)", panel["ret_bond"], "VFITX")
    out = pd.DataFrame(rows, columns=["series", "vs", "from", "days", "sim_cagr", "real_cagr", "daily_corr", "track_err"])
    return out


if __name__ == "__main__":
    p = build_panel()
    print("panel %s -> %s, %d days" % (p.index[0].date(), p.index[-1].date(), len(p)))
    print("first day with bonds:", p["ret_bond"].first_valid_index().date(),
          "| real VIX from:", p.index[p["vix_real"]][0].date())
    print("VIX proxy fit (const, rv21, rv63):", [round(b, 3) for b in p.attrs["vix_proxy_beta"]])
    v = validate(p)
    pd.set_option("display.width", 200)
    print(v.to_string(index=False, formatters={"sim_cagr": "{:.2%}".format, "real_cagr": "{:.2%}".format,
                                               "daily_corr": "{:.4f}".format, "track_err": "{:.2%}".format}))
    # dividend splice sanity: pre-1988 built TR vs price
    pre = p.loc[:"1987-12-31"]
    print("pre-1988 TR CAGR %.2f%% vs price-only %.2f%%" % (100 * _cagr(pre["ret_spx"]), 100 * _cagr(pre["sp"].pct_change())))
    print("worst S&P days:", ", ".join("%s %.1f%%" % (d.date(), 100 * r) for d, r in p["ret_spx"].nsmallest(4).items()))
