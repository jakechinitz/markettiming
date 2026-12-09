#!/usr/bin/env node
// Runs the dashboard's own config.js / data.js / strategy.js under Node and
// exports the lag-aware composite score for every trading day, so the Python
// backtest uses exactly the signal the tool computes (no re-implementation).
//
//   node export_signals.js            -> data/signals.csv, data/aux.json
//
// FRED series come from the dashboard's pre-fetched files (same data the live
// tool uses); Yahoo and Shiller are fetched directly (no CORS under Node).
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const ROOT = path.join(__dirname, '..');
const OUT = path.join(__dirname, 'data');
const SITE = process.env.MT_SITE || 'https://jakechinitz.github.io/markettiming';
const UA = { 'User-Agent': 'Mozilla/5.0' };

const ctx = vm.createContext({
    console, fetch, AbortController, setTimeout, clearTimeout, URLSearchParams,
    Uint8Array, Date, Math, JSON, Promise, Object, Array, Number, String, Set, Map, parseFloat, parseInt, isNaN,
    XLSX: require('xlsx'),
    window: { location: { search: '' } },
    document: { getElementById: () => null },
});
for (const f of ['config.js', 'data.js', 'strategy.js']) {
    vm.runInContext(fs.readFileSync(path.join(ROOT, f), 'utf8'), ctx, { filename: f });
}
const { CONFIG, DataStore, Strategy } = vm.runInContext('({ CONFIG, DataStore, Strategy })', ctx);

async function get(url, tries = 4) {
    let last;
    for (let i = 0; i < tries; i++) {
        try {
            const r = await fetch(url, { headers: UA });
            if (!r.ok) throw new Error(`HTTP ${r.status}`);
            return r;
        } catch (e) { last = e; await new Promise(r => setTimeout(r, 1500 * (i + 1))); }
    }
    throw new Error(`${url}: ${last.message}`);
}

// FRED: dashboard's pre-fetched CSV first, then a local copy from nowcast_data.py, then FRED itself.
DataStore.fetchFred = async function (seriesId, startDate) {
    let csv;
    const local = path.join(OUT, `fred_${seriesId}.csv`);
    try { csv = await (await get(`${SITE}/data/fred/${seriesId}.csv`, 2)).text(); }
    catch (e) {
        if (fs.existsSync(local)) csv = fs.readFileSync(local, 'utf8');
        else csv = await (await get(`https://fred.stlouisfed.org/graph/fredgraph.csv?id=${seriesId}`, 6)).text();
    }
    const data = this._parseFredCsv(csv, seriesId);
    return startDate ? data.filter(d => d.date >= startDate) : data;
};
// Yahoo: full daily history (the browser tool limits itself to 35 years).
DataStore.fetchYahoo = async function (symbol) {
    const p1 = Math.floor(Date.UTC(1950, 0, 1) / 1000), p2 = Math.floor(Date.now() / 1000);
    const url = `https://query1.finance.yahoo.com/v8/finance/chart/${encodeURIComponent(symbol)}?period1=${p1}&period2=${p2}&interval=1d&includeAdjustedClose=true`;
    return this._parseYahooJson(await (await get(url)).json(), symbol);
};
// Shiller: direct only (skip the browser CORS proxies).
DataStore._fetchWithProxies = async function (url) { return get(url.replace(/^http:/, 'https:')).catch(() => get(url)); };
// Same-origin paths (e.g. data/shiller/shiller.csv) resolve against the deployed site.
const _fetchAbs = DataStore._fetch.bind(DataStore);
DataStore._fetch = (url, t) => _fetchAbs(/^https?:/.test(url) ? url : `${SITE}/${url}`, t);

// getLaggedValue is a linear scan; replace with an equivalent binary search
// (verified against the original below) so a daily export is fast.
const origLagged = DataStore.getLaggedValue.bind(DataStore);
const confirmedCache = {};
function fastLagged(seriesName, dateStr, lagMonths) {
    const data = DataStore.processed[seriesName];
    if (!data || data.length === 0) return null;
    let c = confirmedCache[seriesName];
    if (!c) {
        // original semantics: walk in order, skip nowcast, stop at first date > target
        c = confirmedCache[seriesName] = data.filter(d => !d.nowcast);
    }
    const t = new Date(dateStr); t.setMonth(t.getMonth() - lagMonths);
    const target = t.toISOString().substring(0, 10);
    let lo = 0, hi = c.length - 1, ans = -1;
    while (lo <= hi) { const m = (lo + hi) >> 1; if (c[m].date <= target) { ans = m; lo = m + 1; } else hi = m - 1; }
    return ans >= 0 ? c[ans] : null;
}

// windows: z-score look-back per metric in DATA POINTS (0 = all history up to that date, the tool's default).
// CAPE / P/IE / VIX are monthly (360 = 30 years); equity allocation is quarterly (120 = 30 years).
function statsFor(windows) {
    const w = Object.assign({ alloc: 0, cape: 0, pie: 0, vix: CONFIG.STRATEGY.VIX_ROLLING_MONTHS }, windows || {});
    return {
        alloc: DataStore.buildRollingStatsLookup('equityAlloc', w.alloc),
        cape: DataStore.buildRollingStatsLookup('cape', w.cape),
        pie: DataStore.buildRollingStatsLookup('pie', w.pie),
        vixRolling: DataStore.buildRollingStatsLookup('vix', w.vix),
    };
}

function scoreAll(dates, lagOverrides, windows) {
    const saved = { ...CONFIG.PUB_LAG };
    Object.assign(CONFIG.PUB_LAG, lagOverrides || {});
    Strategy._backtestStats = windows ? statsFor(windows) : null;
    const out = dates.map(d => { const r = Strategy.computeLaggedScore(d); return { score: r.score, count: r.count, trend: r.context.trend }; });
    Object.assign(CONFIG.PUB_LAG, saved);
    Strategy._backtestStats = null;
    return out;
}

(async () => {
    fs.mkdirSync(OUT, { recursive: true });
    const res = await DataStore.loadAllSeries();
    console.log(`loaded ${res.loadedCount}/${res.total}`);
    for (const [k, s] of Object.entries(DataStore.status)) console.log(`  ${k}: ${s.ok ? 'OK ' + (s.count ?? '') : 'FAIL ' + s.error}`);
    if (res.failedCount) throw new Error('some series failed; refusing to export a partial signal');

    const sp = DataStore.processed.sp500.filter(d => d.ma200 !== null);
    const dates = sp.map(d => d.date);

    // verify the fast lookup against the tool's own implementation
    Strategy.getRealizedVolAtDate = () => null; // only used for display context
    const sample = dates.filter((_, i) => i % 61 === 0);
    const slow = scoreAll(sample);
    DataStore.getLaggedValue = fastLagged;
    const fast = scoreAll(sample);
    const bad = sample.filter((_, i) => slow[i].score !== fast[i].score || slow[i].count !== fast[i].count);
    if (bad.length) throw new Error(`fast lookup mismatch on ${bad.length} dates, e.g. ${bad[0]}`);
    console.log(`fast lookup verified on ${sample.length} dates`);

    const tool = scoreAll(dates);
    // Z.1 household data for a quarter (dated at the quarter's first day) is
    // published ~2.5 months after quarter END, i.e. ~5.5 months after its date.
    const strict = scoreAll(dates, { EQUITY_ALLOC: 6 });
    // research variants: 30-year (360-month) z-score look-back for the valuation metrics
    const val30 = scoreAll(dates, null, { cape: 360, pie: 360 });
    const val30a = scoreAll(dates, null, { cape: 360, pie: 360, alloc: 120 });

    const lines = ['date,sp,ma200,score,trend,count,score_strict,score_val30,score_val30a'];
    dates.forEach((d, i) => lines.push([d, sp[i].value, sp[i].ma200.toFixed(4), tool[i].score, tool[i].trend ?? '', tool[i].count,
        strict[i].score, val30[i].score, val30a[i].score].join(',')));
    fs.writeFileSync(path.join(OUT, 'signals.csv'), lines.join('\n') + '\n');

    const aux = {
        generated: new Date().toISOString(),
        vix: DataStore.raw.vix.map(d => [d.date, d.value]),
        dff: DataStore.raw.fedFunds.map(d => [d.date, d.value]),
        cpi: DataStore.raw.cpi.map(d => [d.date, d.value]),
        shiller: DataStore.raw.shiller.filter(d => d.sp500 && d.dividend).map(d => [d.date, d.sp500, d.dividend]),
    };
    fs.writeFileSync(path.join(OUT, 'aux.json'), JSON.stringify(aux));
    const last = dates.length - 1;
    console.log(`wrote ${dates.length} days ${dates[0]} -> ${dates[last]}; latest score ${tool[last].score} (strict ${strict[last].score}, val30 ${val30[last].score}, val30a ${val30a[last].score}), trend ${tool[last].trend}`);
    for (const [name, w] of [['all history', {}], ['30-year', { cape: 360, pie: 360, alloc: 120 }]]) {
        const st = statsFor(w), m = dates[last].substring(0, 7);
        const z = (k, s) => { const x = DataStore.getLatestConfirmed(s); const keys = Object.keys(st[k]).sort(); const q = st[k][x.date.substring(0, 7)] || st[k][keys[keys.length - 1]]; return q ? `${s} ${x.value.toFixed(2)} mean ${q.mean.toFixed(2)} z ${((x.value - q.mean) / q.stddev).toFixed(2)}` : `${s} n/a`; };
        console.log(`  ${name}: ${z('cape', 'cape')} | ${z('pie', 'pie')} | ${z('alloc', 'equityAlloc')}`);
    }
})().catch(e => { console.error('EXPORT FAILED:', e.message); process.exit(1); });
