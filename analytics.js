// Backtest engines and the detailed metrics under the backtest chart.
// Both engines return the same shape, one entry per trading day:
//   { dates, strat, bench, cash, expo, defensive, changes }
// strat/bench: value of $10,000. cash: that day's T-bill (or fed funds) return.
// expo: S&P exposure held that day. changes: moves between the normal and defensive books.
const Backtest = {
    START: 10000,
    TDAYS: 252,

    // The leveraged strategy's fund and trading costs (same as backtest/market.py)
    LEV_EXPENSE: 0.0091,   // 3x fund expense ratio
    LEV_SPREAD: 0.0075,    // financing spread over fed funds
    TRADE_COST: 0.0005,    // per unit of turnover

    // Value on or before each of `dates` from an ascending [{date, value}] series (null before it starts)
    _align(series, dates) {
        let j = -1;
        return dates.map(d => {
            while (j + 1 < series.length && series[j + 1].date <= d) j++;
            return j >= 0 ? series[j].value : null;
        });
    },

    // ─── Composite model: S&P price only, cash earns nothing ───────────
    runComposite(toggles) {
        const S = Strategy;
        const sp = DataStore.processed.sp500 || [];
        const monthly = DataStore.getMonthlyValues(sp);
        if (monthly.length < 2) return null;

        let strategyValue = this.START;
        const first = sp.findIndex(d => d.date === monthly[0].date);
        const days = sp.slice(first);
        const fed = this._align(DataStore.processed.fedFunds || [], days.map(d => d.date));
        const out = {
            dates: [days[0].date], strat: [this.START], bench: [this.START], cash: [0],
            expo: [0], defensive: [false], changes: 0,
        };
        let day = 1, wasDefensive = null;

        // Active put hedge state (for put_hedge toggle)
        let activePut = null; // { entryMonth, strike, numPuts }

        for (let i = 1; i < monthly.length; i++) {
            const prevPrice = monthly[i - 1].value;
            const currPrice = monthly[i].value;

            const lagged = S.computeLaggedScore(monthly[i - 1].date);
            const trendSignal = S.gatedTrend(lagged.context.trend ?? 0, monthly[i - 1].date, toggles);
            const alloc = S.scoreToAllocation(lagged.score, trendSignal, toggles.full_100);
            const defensive = lagged.score <= 0 && trendSignal === -1;
            if (wasDefensive !== null && defensive !== wasDefensive) out.changes++;
            wasDefensive = defensive;

            const startValue = strategyValue;
            for (; day < days.length && days[day].date <= monthly[i].date; day++) {
                out.dates.push(days[day].date);
                out.strat.push(startValue * (1 + alloc * (days[day].value / prevPrice - 1)));
                out.bench.push(this.START * days[day].value / days[0].value);
                out.cash.push((fed[day - 1] ?? 0) / 100 / this.TDAYS);
                out.expo.push(alloc);
                out.defensive.push(defensive);
            }
            strategyValue = startValue * (1 + alloc * (currPrice / prevPrice - 1));

            // ─── Put hedge logic ─────────────────────────────────────
            if (toggles.put_hedge) {
                const putThreshold = toggles.put_hedge_threshold ?? 0;
                const shouldHedge = lagged.score <= putThreshold && trendSignal === -1;

                // Settle when in the money (puts "print") or at expiry
                if (activePut) {
                    const monthsHeld = i - activePut.entryMonth;
                    const isITM = currPrice < activePut.strike;
                    if (isITM) {
                        // Reprice with remaining time value using BS
                        const remainingT = Math.max(0, S.PUT_HEDGE.TENOR_MONTHS - monthsHeld) / 12;
                        const vol = S.getImpliedVol(monthly[i].date);
                        strategyValue += S.bsPutPrice(currPrice, activePut.strike, remainingT, vol) * currPrice * activePut.numPuts;
                    }
                    // Expired out of the money is worthless: the premium was already deducted
                    if (isITM || monthsHeld >= S.PUT_HEDGE.TENOR_MONTHS) activePut = null;
                }

                // Buy new puts if in crisis and no active position
                if (shouldHedge && !activePut) {
                    const premium = strategyValue * S.PUT_HEDGE.PREMIUM_PCT;
                    const strike = currPrice * (1 - S.PUT_HEDGE.STRIKE_OTM);
                    const vol = S.getImpliedVol(monthly[i].date);
                    const putCostPerUnit = S.bsPutPrice(currPrice, strike, S.PUT_HEDGE.TENOR_MONTHS / 12, vol) * currPrice;
                    if (putCostPerUnit > 0) {
                        strategyValue -= premium; // pay the premium
                        activePut = { entryMonth: i, strike, numPuts: premium / putCostPerUnit };
                    }
                }
                out.strat[out.strat.length - 1] = strategyValue;
            }
        }
        return out;
    },

    // ─── Leveraged strategy ────────────────────────────────────────────
    // Same mechanics as backtest/engine.py: decided at each month-end close, traded and rebalanced
    // at the next close; dividends, fund expenses, financing and trading costs included.
    // extras: { sp500tr, tnx, irx } from DataStore.loadBacktestExtras()
    runLeveraged(toggles, extras) {
        const S = Strategy;
        const sp = DataStore.processed.sp500 || [];
        const points = DataStore.getMonthlyValues(sp.filter(d => d.ma200 !== null && d.ma200 !== undefined));
        if (points.length < 2) return null;
        const days = sp.slice(sp.findIndex(d => d.date === points[0].date));
        const dates = days.map(d => d.date);
        const n = days.length;

        const tr = this._align(extras.sp500tr, dates);
        const trDates = new Set(extras.sp500tr.map(d => d.date));
        const tnx = this._align(extras.tnx, dates).map(v => v === null ? null : v / 100);
        const ff = this._align(DataStore.processed.fedFunds || [], dates).map(v => v === null ? null : v / 100);
        const irx = this._align(extras.irx, dates).map((v, i) => v === null ? ff[i] : v / 100);

        // Newest month included: its decision is only traded if a later close exists
        const decisions = new Map(points.slice(0, -1).map(p => [p.date, S.leveragedDecision(p, toggles)]));
        const weights = d => d.defensive
            ? (d.safe === 'T-bills' ? [0.4, 0, 0, 0.6] : [0.4, 0, 0.6, 0])
            : [0.6, 0.4, 0, 0];
        const exposure = w => w[0] + 3 * w[1];

        let current = decisions.get(dates[0]);
        let w = weights(current);
        let hold = w.map(x => x * this.START);      // S&P, 3x fund, Treasuries, T-bills
        let bench = this.START, pending = null;
        const out = {
            dates, strat: [this.START], bench: [this.START], cash: [0],
            expo: [0], defensive: [current.defensive], changes: 0,
        };
        for (let i = 1; i < n; i++) {
            const rs = trDates.has(dates[i]) && trDates.has(dates[i - 1])
                ? tr[i] / tr[i - 1] - 1 : days[i].value / days[i - 1].value - 1;
            const rLev = 3 * rs - 2 * ((ff[i - 1] ?? 0) + this.LEV_SPREAD) / this.TDAYS - this.LEV_EXPENSE / this.TDAYS;
            const rBond = this._parBondReturn(tnx[i - 1], tnx[i]);
            const rCash = (irx[i - 1] ?? 0) / this.TDAYS;
            out.expo.push(exposure(w));
            out.defensive.push(current.defensive);
            hold = [hold[0] * (1 + rs), hold[1] * (1 + rLev), hold[2] * (1 + rBond), hold[3] * (1 + rCash)];
            bench *= 1 + rs;
            let total = hold.reduce((a, b) => a + b, 0);

            if (pending) {
                if (pending.defensive !== current.defensive) out.changes++;
                current = pending;
                w = weights(current);
                const target = w.map(x => x * total);
                const turnover = target.reduce((a, x, k) => a + Math.abs(x - hold[k]), 0) / total;
                total *= 1 - turnover * this.TRADE_COST;
                hold = w.map(x => x * total);
                pending = null;
            }
            if (decisions.has(dates[i])) pending = decisions.get(dates[i]);

            out.strat.push(total);
            out.bench.push(bench);
            out.cash.push(rCash);
        }
        return out;
    },

    // One-day total return of a 10-year par Treasury bought yesterday at yield y0
    _parBondReturn(y0, y1) {
        if (y0 === null || y1 === null) return 0;
        const periods = 20;
        const disc = Math.pow(1 + y1 / 2, -periods);
        const price = Math.abs(y1) < 1e-9 ? 1 + y0 * 10 : (y0 / y1) * (1 - disc) + disc;
        return price - 1 + y0 / this.TDAYS;
    },

    // Index of the last day of each month
    monthEnds(dates) {
        const ix = [];
        dates.forEach((d, i) => { if (i === dates.length - 1 || dates[i + 1].substring(0, 7) !== d.substring(0, 7)) ix.push(i); });
        return ix;
    },

    // ─── Metrics ───────────────────────────────────────────────────────
    _years(a, b) { return Math.max((new Date(b) - new Date(a)) / (365.25 * 86400000), 1 / 12); },

    // Everything measured on one line by itself
    lineMetrics(dates, values, cash) {
        const n = values.length;
        const ret = [], ex = [];
        for (let i = 1; i < n; i++) { const r = values[i] / values[i - 1] - 1; ret.push(r); ex.push(r - cash[i]); }
        const mean = a => a.reduce((s, x) => s + x, 0) / a.length;
        const mu = mean(ret), sd = Math.sqrt(ret.reduce((s, x) => s + (x - mu) ** 2, 0) / (ret.length - 1));
        const down = Math.sqrt(mean(ex.map(x => Math.min(x, 0) ** 2)));
        const root = Math.sqrt(this.TDAYS);

        const cagr = Math.pow(values[n - 1] / values[0], 1 / this._years(dates[0], dates[n - 1])) - 1;
        const dds = this.drawdowns(dates, values);
        const maxDD = dds.length ? dds.reduce((a, b) => (b.depth < a.depth ? b : a)) : null;
        let peak = values[0], sq = 0, u10 = 0, u20 = 0;
        values.forEach(v => { peak = Math.max(peak, v); const d = v / peak - 1; sq += d * d; if (d < -0.1) u10++; if (d < -0.2) u20++; });
        const ulcer = Math.sqrt(sq / n);
        const longest = dds.length ? dds.reduce((a, b) => (b.days > a.days ? b : a)) : null;

        const me = this.monthEnds(dates);
        const monthly = [];
        for (let k = 1; k < me.length; k++) monthly.push({ date: dates[me[k]], ret: values[me[k]] / values[me[k - 1]] - 1 });
        const sorted = monthly.map(m => m.ret).sort((a, b) => a - b);
        const tail = sorted.slice(0, Math.max(1, Math.floor(sorted.length * 0.05)));
        let worst12 = null;
        for (let i = this.TDAYS; i < n; i++) { const r = values[i] / values[i - this.TDAYS] - 1; if (worst12 === null || r < worst12) worst12 = r; }
        const byRet = (a, b) => a.ret - b.ret;
        const ms = [...monthly].sort(byRet);
        let wd = 0;
        ret.forEach((r, i) => { if (r < ret[wd]) wd = i; });

        return {
            cagr, final: values[n - 1], total: values[n - 1] / values[0] - 1,
            vol: sd * root, downside: down * root,
            sharpe: sd > 0 ? mean(ex) / sd * root : null, sortino: down > 0 ? mean(ex) / down * root : null,
            maxDD: maxDD ? maxDD.depth : 0, maxDDInfo: maxDD, ulcer, longest,
            under10: u10 / n, under20: u20 / n,
            calmar: maxDD ? cagr / -maxDD.depth : null, martin: ulcer > 0 ? mean(ex) * this.TDAYS / ulcer : null,
            worstDay: { date: dates[wd + 1], ret: ret[wd] }, worst12,
            monthly, bestMonth: ms[ms.length - 1], worstMonth: ms[0],
            upMonths: monthly.filter(m => m.ret > 0).length / monthly.length, tail: mean(tail),
        };
    },

    // Every fall from a high and back to it: { peak, trough, recovered|null, depth, days }
    drawdowns(dates, values) {
        const out = [];
        let p = 0, t = -1;
        const close = (end, recovered) => {
            if (t < 0) return;
            out.push({
                peak: dates[p], trough: dates[t], recovered: recovered ? dates[end] : null,
                depth: values[t] / values[p] - 1, days: (new Date(dates[end]) - new Date(dates[p])) / 86400000, pi: p, ti: t,
            });
            t = -1;
        };
        for (let i = 1; i < values.length; i++) {
            if (values[i] >= values[p]) { close(i, true); p = i; }
            else if (t < 0 || values[i] < values[t]) t = i;
        }
        close(values.length - 1, false);
        return out;
    },

    // The strategy measured against buy & hold, on monthly returns
    relativeMetrics(a, b) {
        const x = b.monthly.map(m => m.ret), y = a.monthly.map(m => m.ret), n = x.length;
        const mean = v => v.reduce((s, q) => s + q, 0) / v.length;
        const mx = mean(x), my = mean(y);
        let sxy = 0, sxx = 0, syy = 0;
        for (let i = 0; i < n; i++) { sxy += (x[i] - mx) * (y[i] - my); sxx += (x[i] - mx) ** 2; syy += (y[i] - my) ** 2; }
        const diff = y.map((v, i) => v - x[i]), md = mean(diff);
        const te = Math.sqrt(diff.reduce((s, d) => s + (d - md) ** 2, 0) / (n - 1)) * Math.sqrt(12);
        const capture = up => {
            const k = x.map((v, i) => i).filter(i => (up ? x[i] > 0 : x[i] < 0));
            const geo = v => Math.pow(k.reduce((s, i) => s * (1 + v[i]), 1), 1 / k.length) - 1;
            return k.length ? geo(y) / geo(x) : null;
        };
        return {
            beta: sxy / sxx, corr: sxy / Math.sqrt(sxx * syy), te, info: te > 0 ? md * 12 / te : null,
            up: capture(true), down: capture(false), ahead: diff.filter(d => d > 0).length / n,
        };
    },

    // Calendar years; `partial` when the data does not cover the whole year
    calendarYears(bt) {
        const me = this.monthEnds(bt.dates), last = {};
        me.forEach(i => { last[bt.dates[i].substring(0, 4)] = i; });
        let prev = 0;
        const lastDate = bt.dates[bt.dates.length - 1];
        return Object.keys(last).sort().map(y => {
            const i = last[y];
            const row = {
                year: y, strat: bt.strat[i] / bt.strat[prev] - 1, bench: bt.bench[i] / bt.bench[prev] - 1,
                partial: (prev === 0 && bt.dates[0].substring(0, 4) === y)
                    || (y === lastDate.substring(0, 4) && !(lastDate.substring(5, 7) === '12' && Strategy.monthIsComplete(lastDate))),
                empty: i === prev,
            };
            prev = i;
            return row;
        }).filter(r => !r.empty);
    },

    trailing(bt) {
        const n = bt.dates.length - 1, end = bt.dates[n];
        const rows = [];
        const add = (label, i) => {
            const yrs = this._years(bt.dates[i], end), ann = yrs > 1.01;
            const f = v => (ann ? Math.pow(v[n] / v[i], 1 / yrs) : v[n] / v[i]) - 1;
            rows.push({ label, strat: f(bt.strat), bench: f(bt.bench) });
        };
        const onOrBefore = d => { let k = -1; for (let i = 0; i <= n && bt.dates[i] <= d; i++) k = i; return k; };
        const ytd = onOrBefore(`${+end.substring(0, 4) - 1}-12-31`);
        if (ytd >= 0) add(`${end.substring(0, 4)}${end.substring(5) === '12-31' ? '' : ' to date'}`, ytd);
        for (const y of [1, 3, 5, 10, 15, 20, 25, 30]) {
            const k = onOrBefore(DataStore._monthsBefore(end, 12 * y));
            if (k >= 0) add(`${y} year${y > 1 ? 's' : ''}`, k);
        }
        add('Since start', 0);
        return rows;
    },

    // Every window of the given length, stepping a month at a time
    rolling(bt) {
        const me = this.monthEnds(bt.dates);
        return [1, 3, 5, 10].map(y => {
            const s = [], b = [];
            for (let k = 12 * y; k < me.length; k++) {
                const g = v => Math.pow(v[me[k]] / v[me[k - 12 * y]], 1 / y) - 1;
                s.push(g(bt.strat)); b.push(g(bt.bench));
            }
            if (!s.length) return null;
            const med = v => { const q = [...v].sort((p, r) => p - r), m = q.length >> 1; return q.length % 2 ? q[m] : (q[m - 1] + q[m]) / 2; };
            return {
                years: y, count: s.length, ahead: s.filter((v, i) => v > b[i]).length / s.length,
                worst: Math.min(...s), worstBench: Math.min(...b), median: med(s), medianBench: med(b),
            };
        }).filter(Boolean);
    },

    CRISES: [
        ['Dot-com crash', '2000-03-01', '2002-12-31'], ['Financial crisis', '2007-10-01', '2009-06-30'],
        ['2011 debt-ceiling drop', '2011-04-01', '2011-12-31'], ['Late 2018', '2018-09-01', '2019-04-30'],
        ['Covid crash', '2020-02-01', '2020-08-31'], ['2022 bear market', '2022-01-01', '2022-12-31'],
        ['2025 tariff drop', '2025-02-01', '2025-06-30'],
    ],

    // Return and worst fall inside each window
    crises(bt) {
        return this.CRISES.map(([name, from, to]) => {
            const ix = bt.dates.map((d, i) => i).filter(i => bt.dates[i] >= from && bt.dates[i] <= to);
            if (!ix.length || bt.dates[0] > from) return null;
            const stat = v => {
                let peak = v[ix[0]], dd = 0;
                ix.forEach(i => { peak = Math.max(peak, v[i]); dd = Math.min(dd, v[i] / peak - 1); });
                return { dd, ret: v[ix[ix.length - 1]] / v[Math.max(ix[0] - 1, 0)] - 1 };
            };
            return { name, from, to, strat: stat(bt.strat), bench: stat(bt.bench), defensive: ix.filter(i => bt.defensive[i]).length / ix.length };
        }).filter(Boolean);
    },

    // ─── Rendering ─────────────────────────────────────────────────────
    renderDetails(bt, a, b, name) {
        const el = document.getElementById('strategy-details');
        if (!el) return;
        const pct = (v, d = 1) => (v === null || v === undefined || !isFinite(v) ? '—' : `${(v * 100).toFixed(d).replace('-', '−')}%`);
        const num = (v, d = 2) => (v === null || v === undefined || !isFinite(v) ? '—' : v.toFixed(d).replace('-', '−'));
        const usd = v => '$' + v.toLocaleString('en-US', { maximumFractionDigits: 0 });
        const day = d => new Date(d + 'T00:00:00Z').toLocaleDateString('en-US', { month: 'short', day: 'numeric', year: 'numeric', timeZone: 'UTC' });
        const mon = d => new Date(d + 'T00:00:00Z').toLocaleDateString('en-US', { month: 'short', year: 'numeric', timeZone: 'UTC' });
        const span = days => (days >= 730 ? `${(days / 365.25).toFixed(1)} years` : `${Math.round(days / 30.44)} months`);
        const diff = v => `<td class="${v > 0.0005 ? 'signal-bullish' : v < -0.0005 ? 'signal-bearish' : ''}">${v >= 0.0005 ? '+' : ''}${(Math.round(v * 1000) / 10 || 0).toFixed(1).replace('-', '−')}</td>`;
        const sub = t => `<span class="metric-sub">${t}</span>`;
        const table = (head, rows) => `<div class="table-scroll"><table class="allocation-table metrics-table"><thead><tr>${head.map(h => `<th>${h}</th>`).join('')}</tr></thead><tbody>${rows.join('')}</tbody></table></div>`;
        const row = (label, s, h) => `<tr><td>${label}</td><td>${s}</td><td>${h}</td></tr>`;
        const card = (title, body, note = '', wide = false) => `<div class="signal-card${wide ? ' wide' : ''}"><h3>${title}</h3>${body}${note ? `<p class="metrics-note">${note}</p>` : ''}</div>`;

        const rel = this.relativeMetrics(a, b);
        const years = this.calendarYears(bt), full = years.filter(y => !y.partial);
        const pick = (k, f) => full.reduce((p, q) => (f(q[k], p[k]) ? q : p));
        const yr = (k, f) => { if (!full.length) return '—'; const y = pick(k, f); return `${pct(y[k])} ${sub(y.year)}`; };
        const more = (x, y) => x > y, less = (x, y) => x < y;
        const avg = bt.expo.slice(1).reduce((s, x) => s + x, 0) / (bt.expo.length - 1);
        const defShare = bt.defensive.slice(1).filter(Boolean).length / (bt.defensive.length - 1);
        const span0 = this._years(bt.dates[0], bt.dates[bt.dates.length - 1]);
        const H = ['', 'Strategy', 'S&amp;P 500'];
        const ddSpan = m => (m.maxDDInfo ? `${pct(m.maxDD)} ${sub(`${mon(m.maxDDInfo.peak)} to ${mon(m.maxDDInfo.trough)}`)}` : '—');
        const long = m => (m.longest ? `${span(m.longest.days)} ${sub(`from ${mon(m.longest.peak)}${m.longest.recovered ? '' : ', ongoing'}`)}` : '—');

        const returns = table(H, [
            row('Return per year', pct(a.cagr), pct(b.cagr)),
            row('Growth of $10,000', usd(a.final), usd(b.final)),
            row('Best year', yr('strat', more), yr('bench', more)),
            row('Worst year', yr('strat', less), yr('bench', less)),
            row('Years with a gain', pct(full.filter(y => y.strat > 0).length / full.length, 0), pct(full.filter(y => y.bench > 0).length / full.length, 0)),
            row('Best month', `${pct(a.bestMonth.ret)} ${sub(mon(a.bestMonth.date))}`, `${pct(b.bestMonth.ret)} ${sub(mon(b.bestMonth.date))}`),
            row('Worst month', `${pct(a.worstMonth.ret)} ${sub(mon(a.worstMonth.date))}`, `${pct(b.worstMonth.ret)} ${sub(mon(b.worstMonth.date))}`),
            row('Months with a gain', pct(a.upMonths, 0), pct(b.upMonths, 0)),
        ]);
        const risk = table(H, [
            row('Worst drawdown', ddSpan(a), ddSpan(b)),
            row('Longest time below a high', long(a), long(b)),
            row('Time more than 10% below', pct(a.under10, 0), pct(b.under10, 0)),
            row('Time more than 20% below', pct(a.under20, 0), pct(b.under20, 0)),
            row('Ulcer index', pct(a.ulcer), pct(b.ulcer)),
            row('Volatility', pct(a.vol), pct(b.vol)),
            row('Worst day', `${pct(a.worstDay.ret)} ${sub(day(a.worstDay.date))}`, `${pct(b.worstDay.ret)} ${sub(day(b.worstDay.date))}`),
            row('Worst 12 months', pct(a.worst12), pct(b.worst12)),
            row('Average of the worst 5% of months', pct(a.tail), pct(b.tail)),
        ]);
        const ratios = table(H, [
            row('Sharpe', num(a.sharpe), num(b.sharpe)),
            row('Sortino', num(a.sortino), num(b.sortino)),
            row('Calmar', num(a.calmar), num(b.calmar)),
            row('Martin', num(a.martin), num(b.martin)),
        ]);
        const relative = `<div class="table-scroll"><table class="allocation-table metrics-table"><tbody>${[
            ['Beta', num(rel.beta)], ['Correlation', num(rel.corr)],
            ['Share of S&amp;P gains captured', pct(rel.up, 0)], ['Share of S&amp;P losses captured', pct(rel.down, 0)],
            ['Months ahead of the S&amp;P', pct(rel.ahead, 0)],
            ['Full years ahead of the S&amp;P', `${full.filter(y => y.strat > y.bench).length} of ${full.length}`],
            ['Tracking error', pct(rel.te)], ['Information ratio', num(rel.info)],
            ['Average S&amp;P exposure', `${num(avg)}x`], ['Time in the defensive book', pct(defShare, 0)],
            ['Moves in or out of defensive', `${bt.changes} ${sub(`${(bt.changes / span0).toFixed(1)} a year`)}`],
        ].map(r => `<tr><td>${r[0]}</td><td>${r[1]}</td></tr>`).join('')}</tbody></table></div>`;

        const trailing = table(['', 'Strategy', 'S&amp;P 500', 'Gap'], this.trailing(bt).map(r =>
            `<tr><td>${r.label}</td><td>${pct(r.strat)}</td><td>${pct(r.bench)}</td>${diff(r.strat - r.bench)}</tr>`));
        const rolling = table(['Held for', 'Ahead of S&amp;P', 'Median', 'S&amp;P median', 'Worst', 'S&amp;P worst'], this.rolling(bt).map(r =>
            `<tr><td>${r.years}&nbsp;year${r.years > 1 ? 's' : ''}</td><td>${pct(r.ahead, 0)}</td><td>${pct(r.median)}</td><td>${pct(r.medianBench)}</td><td>${pct(r.worst)}</td><td>${pct(r.worstBench)}</td></tr>`));
        const crises = table(['Episode', 'Worst fall', 'S&amp;P worst fall', 'Return', 'S&amp;P return', 'Time defensive'], this.crises(bt).map(c =>
            `<tr><td>${c.name} ${sub(`${mon(c.from)} to ${mon(c.to)}`)}</td><td>${pct(c.strat.dd)}</td><td>${pct(c.bench.dd)}</td><td>${pct(c.strat.ret)}</td><td>${pct(c.bench.ret)}</td><td>${pct(c.defensive, 0)}</td></tr>`));
        const worst = [...this.drawdowns(bt.dates, bt.strat)].sort((p, q) => p.depth - q.depth).slice(0, 5);
        const dds = table(['Fall', 'High', 'Low', 'Back to the high', 'Time below', 'S&amp;P, high to low'], worst.map(d =>
            `<tr><td>${pct(d.depth)}</td><td>${day(d.peak)}</td><td>${day(d.trough)}</td><td>${d.recovered ? day(d.recovered) : 'Not yet'}</td><td>${span(d.days)}</td><td>${pct(bt.bench[d.ti] / bt.bench[d.pi] - 1)}</td></tr>`));
        const calendar = `<div class="year-grid">${[...years].reverse().map(y =>
            `<div class="year-cell"><span class="year-name">${y.year}${y.partial ? '*' : ''}</span><span>${pct(y.strat)}</span><span class="metric-sub">S&amp;P ${pct(y.bench)}</span></div>`).join('')}</div>`;

        el.innerHTML = `
            <div class="chart-header"><h2>Detailed Results: ${name}</h2>
            <p class="chart-description">${day(bt.dates[0])} to ${day(bt.dates[bt.dates.length - 1])}. Drawdowns are the worst at any daily close, not just month-ends.</p></div>
            <div class="strategy-grid">
                ${card('Returns', returns)}
                ${card('Risk', risk, 'Ulcer index: how deep and how long the falls were, combined. Lower is better.')}
                ${card('Return for the risk taken', ratios, 'All are return over cash divided by a measure of risk, except Calmar, which uses the full return. Sharpe: volatility. Sortino: downside moves only. Calmar: worst drawdown. Martin: ulcer index. Higher is better.')}
                ${card('Every holding period', rolling, 'Returns per year over every window of that length, starting at each month-end.')}
                ${card('Against the S&amp;P 500', relative)}
                ${card('Trailing returns', trailing, 'Per year for periods longer than one year. Gap is in percentage points.')}
                ${card('Market drops', crises, '', true)}
                ${card('Five worst drawdowns', dds, '', true)}
                ${card('Calendar years', calendar, years.some(y => y.partial) ? '* Part of the year only.' : '', true)}
            </div>`;
    },
};
