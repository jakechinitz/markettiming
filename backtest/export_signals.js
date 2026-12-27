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
// A month-end decision must never read a month inside its publication lag: 31 March less 1 month is
// February, not "31 February" rolled over to 3 March.
for (const [d, lag, want] of [['2026-03-31', 1, '2026-02-28'], ['2024-03-31', 1, '2024-02-29'], ['2026-12-31', 1, '2026-11-30'],
    ['2026-04-30', 2, '2026-02-28'], ['2026-01-31', 2, '2025-11-30'], ['2026-06-15', 0, '2026-06-15']]) {
    const got = DataStore._monthsBefore(d, lag);
    if (got !== want) throw new Error(`publication lag: ${d} less ${lag} month(s) gave ${got}, expected ${want}`);
}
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
    const target = DataStore._monthsBefore(dateStr, lagMonths);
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

// Per-signal breakdown of Strategy.computeLaggedScore for one date (same lags, stats and rules).
function components(d) {
    const S = Strategy, P = CONFIG.PUB_LAG, L = (name, lag) => DataStore.getLaggedValue(name, d, lag);
    if (!S._backtestStats) S._backtestStats = statsFor();
    const st = S._backtestStats, c = {};
    const sp = L('sp500', P.SP500);
    if (sp && sp.ma200 !== null) c.trend = sp.value > sp.ma200 ? 1 : -1;
    const u = L('unemployment', P.UNEMPLOYMENT);
    if (u && u.ma12 !== null) { const g = u.value - u.ma12; c.unemp = g < 0 ? 1 : (g >= 0.5 ? -2 : -1); }
    const z = (name, key, lag, w) => {
        const x = L(name, lag); if (!x) return undefined;
        const s = st[key][x.date.substring(0, 7)];
        return s ? S.classifyByZScore(x.value, s).signal * w : undefined;
    };
    c.vix = z('vix', 'vixRolling', P.VIX, 1);
    c.cape = z('cape', 'cape', P.CAPE, 0.5);
    c.pie = z('pie', 'pie', P.PIE ?? P.CAPE, 0.5);
    c.alloc = z('equityAlloc', 'alloc', P.EQUITY_ALLOC, 1);
    const yc = L('yieldCurve', P.YIELD_CURVE);
    if (yc) c.curve = yc.value > CONFIG.STRATEGY.YIELD_CURVE_INVERSION ? 1 : -1;
    const fed = L('fedFunds', P.FED_FUNDS), prior = L('fedFunds', P.FED_FUNDS + 3), cpi = L('cpi', P.CPI);
    if (fed) {
        const ul = L('unemployment', P.UNEMPLOYMENT);
        c.fed = S.classifyFedPolicy(fed.value, prior ? prior.value : null, cpi ? cpi.inflationRate : null,
            !!(ul && ul.ma12 !== null && ul.value > ul.ma12)).signal;
    }
    const total = Object.values(c).filter(v => v !== undefined).reduce((a, b) => a + b, 0);
    return { c, total, vsMa: sp ? sp.value / sp.ma200 - 1 : null, cpi: cpi ? cpi.inflationRate : null,
             ff: fed ? fed.value : null, ffPrior: prior ? prior.value : null };
}

function explain(dates) {
    const keys = ['trend', 'unemp', 'vix', 'cape', 'pie', 'alloc', 'curve', 'fed'];
    console.log(['date', 'S&P vs 200d', ...keys, 'score', 'CPI yoy (known)', 'fed funds (3m ago)'].join('\t'));
    for (const d of dates) {
        const r = components(d), check = Strategy.computeLaggedScore(d).score;
        if (Math.abs(check - r.total) > 1e-9) throw new Error(`${d}: breakdown ${r.total} != tool score ${check}`);
        const f = v => (v === undefined ? '·' : (v > 0 ? '+' : '') + v);
        console.log([d, (100 * r.vsMa).toFixed(1) + '%', ...keys.map(k => f(r.c[k])), f(r.total),
            r.cpi == null ? '' : Number(r.cpi).toFixed(1) + '%', `${r.ff} (${r.ffPrior})`].join('\t'));
    }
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
    if (process.argv[2] === '--explain') {      // node export_signals.js --explain 2022-03-31 2022-11-30 ...
        Strategy.getRealizedVolAtDate = () => null;
        explain(process.argv.slice(3));
        return;
    }
    if (process.argv[2] === '--components') {   // node export_signals.js --components -> data/components.csv (month-ends)
        Strategy.getRealizedVolAtDate = () => null;
        DataStore.getLaggedValue = fastLagged;
        const all = DataStore.processed.sp500.filter(d => d.ma200 !== null).map(d => d.date);
        const ends = all.filter((d, i) => i === all.length - 1 || all[i + 1].substring(0, 7) !== d.substring(0, 7));
        const keys = ['trend', 'unemp', 'vix', 'cape', 'pie', 'alloc', 'curve', 'fed'];
        const lines = ['date,' + keys.join(',') + ',score'];
        for (const d of ends) {
            const r = components(d), check = Strategy.computeLaggedScore(d).score;
            if (Math.abs(check - r.total) > 1e-9) throw new Error(`${d}: breakdown ${r.total} != tool score ${check}`);
            lines.push([d, ...keys.map(k => r.c[k] ?? ''), r.total].join(','));
        }
        fs.writeFileSync(path.join(OUT, 'components.csv'), lines.join('\n') + '\n');
        console.log(`wrote ${ends.length} month-ends to data/components.csv`);
        return;
    }

    if (process.argv[2] === '--lags') {         // node export_signals.js --lags -> data/lags.csv (month-ends, for crash_study.py)
        // The score with the monthly series known sooner than they are published:
        //   now   = this month's figure known at its month-end (a perfect nowcast)
        //   lead1 = next month's figure known (one month of foresight), lead3 = three months
        // Daily series (S&P, VIX, yield curve, fed funds) are real-time in every version.
        Strategy.getRealizedVolAtDate = () => null;
        DataStore.getLaggedValue = fastLagged;
        const all = DataStore.processed.sp500.filter(d => d.ma200 !== null).map(d => d.date);
        const ends = all.filter((d, i) => i === all.length - 1 || all[i + 1].substring(0, 7) !== d.substring(0, 7));
        const shift = k => ({ UNEMPLOYMENT: -k, CPI: -k, EQUITY_ALLOC: -k, CAPE: -k, PIE: -k });
        const base = scoreAll(ends), now = scoreAll(ends, shift(0)), l1 = scoreAll(ends, shift(1)), l3 = scoreAll(ends, shift(3));
        const lines = ['date,score,score_now,score_lead1,score_lead3'];
        ends.forEach((d, i) => lines.push([d, base[i].score, now[i].score, l1[i].score, l3[i].score].join(',')));
        fs.writeFileSync(path.join(OUT, 'lags.csv'), lines.join('\n') + '\n');
        console.log(`wrote ${ends.length} month-ends to data/lags.csv`);
        return;
    }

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
