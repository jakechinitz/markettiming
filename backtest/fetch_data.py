#!/usr/bin/env python3
"""Download the market series the backtest needs (Yahoo Finance daily history).

    python fetch_data.py        -> data/yahoo_<SYMBOL>.csv

^SP500TR  S&P 500 total return (1988+)      ^TNX  10y Treasury yield (1962+)
^IRX      13-week T-bill yield (1960+)      UPRO/SSO/SPY/IEF/VFITX/VUSTX/TLT: real funds,
                                            used only to VALIDATE the simulated series.
"""
import csv, json, os, sys, time, urllib.parse, urllib.request, datetime as dt

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "data")
SYMBOLS = ["^SP500TR", "^TNX", "^IRX", "UPRO", "SSO", "SPY", "IEF", "VFITX", "VUSTX", "TLT",
           "^VIX3M", "^VIX6M", "^PUT"]   # real vol term structure + Cboe PutWrite index: validate put pricing


def fetch(symbol):
    url = ("https://query1.finance.yahoo.com/v8/finance/chart/%s?period1=-631152000&period2=%d"
           "&interval=1d&includeAdjustedClose=true" % (urllib.parse.quote(symbol), int(time.time())))
    last = None
    for attempt in range(4):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=60) as r:
                res = json.load(r)["chart"]["result"][0]
            ts = res["timestamp"]
            close = res["indicators"]["quote"][0]["close"]
            adj = res["indicators"].get("adjclose", [{}])[0].get("adjclose") or close
            rows = []
            for t, c, a in zip(ts, close, adj):
                if c is None or a is None:
                    continue
                d = dt.datetime.fromtimestamp(t, dt.timezone.utc).date().isoformat()
                rows.append((d, c, a))
            return rows
        except Exception as e:  # network hiccup: back off and retry
            last = e
            time.sleep(2 * (attempt + 1))
    raise RuntimeError("%s: %s" % (symbol, last))


def main():
    os.makedirs(OUT, exist_ok=True)
    for s in SYMBOLS:
        rows = fetch(s)
        path = os.path.join(OUT, "yahoo_%s.csv" % s.replace("^", ""))
        with open(path, "w", newline="") as f:
            w = csv.writer(f)
            w.writerow(["date", "close", "adjclose"])
            w.writerows(rows)
        print("%-9s %6d rows  %s -> %s" % (s, len(rows), rows[0][0], rows[-1][0]))


if __name__ == "__main__":
    sys.exit(main())
