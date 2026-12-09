"""Downloads the inputs used to design and evaluate the nowcasts (FRED).

    python nowcast_data.py   -> data/fred_<ID>.csv
"""
import os, subprocess, sys, time

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "data")
SERIES = [
    "CPIAUCSL", "CPILFESL", "CPIUFDSL", "CPIENGSL", "CUSR0000SETB01",   # CPI: headline, core, food, energy, gasoline (SA)
    "GASREGW", "DCOILWTICO",                                           # weekly retail gasoline, daily WTI
    "UNRATE", "ICSA", "CCSA",                                          # unemployment + weekly claims
    "BOGZ1FL153064486Q",                                               # household equity allocation (Z.1)
]


def get(sid):
    url = "https://fred.stlouisfed.org/graph/fredgraph.csv?id=" + sid
    last = None
    for attempt in range(8):       # curl: honours the system proxy/CA setup more reliably than urllib
        r = subprocess.run(["curl", "--http1.1", "-sS", "-f", "-m", "90", url], capture_output=True)
        if r.returncode == 0 and r.stdout.startswith(b"observation_date") or r.stdout[:4] == b"DATE":
            return r.stdout
        last = r.stderr.decode(errors="replace").strip() or "bad response"
        time.sleep(2 * (attempt + 1))
    raise RuntimeError("%s: %s" % (sid, last))


def main():
    os.makedirs(OUT, exist_ok=True)
    for s in SERIES:
        body = get(s)
        open(os.path.join(OUT, "fred_%s.csv" % s), "wb").write(body)
        print("%-18s %7d bytes" % (s, len(body)))


if __name__ == "__main__":
    sys.exit(main())
