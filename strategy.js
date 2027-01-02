// Strategy computation and backtesting module
const Strategy = {
    controlsInitialized: false,

    // Put hedge parameters
    PUT_HEDGE: {
        STRIKE_OTM: 0.175,      // 17.5% out of the money (midpoint of 15-20%)
        TENOR_MONTHS: 6,        // 6-month puts
        PREMIUM_PCT: 0.03,      // spend 3% of portfolio on put premium
    },

    ADVANCED_TOGGLES: [
        {
            id: 'full_100',
            label: '100% when not reducing',
            description: 'Stay at 100% equity unless score triggers a reduction. Removes the 80% cautious tier — either fully invested or defensively positioned.',
        },
        {
            id: 'put_hedge',
            label: 'Put hedge',
            description: 'Buy 6-month puts at ~17.5% OTM using 3% of portfolio when composite score falls to chosen threshold (below 200d MA required). Sell when ITM.',
            select: { id: 'put_hedge_threshold', label: 'Trigger at score ≤', options: [0, -1, -2], default: 0 },
        },
        {
            id: 'reentry_band',
            label: '2% re-entry band',
            description: 'Once a month-end close is below the 200-day MA, the trend gate stays "below" until a month-end close is more than 2% above it. The +1/-1 trend signal inside the score is unchanged.',
        },
    ],

    // Re-entry band: how far above the 200-day MA a month-end close must be
    // before a broken trend counts as repaired (reentry_band toggle).
    REENTRY_BAND: 0.02,

    // ─── Black-Scholes put pricing ─────────────────────────────────────

    // Cumulative normal distribution (Abramowitz & Stegun approximation)
    normalCDF(x) {
        const a1 = 0.254829592, a2 = -0.284496736, a3 = 1.421413741;
        const a4 = -1.453152027, a5 = 1.061405429, p = 0.3275911;
        const sign = x < 0 ? -1 : 1;
        x = Math.abs(x) / Math.sqrt(2);
        const t = 1.0 / (1.0 + p * x);
        const y = 1.0 - (((((a5 * t + a4) * t) + a3) * t + a2) * t + a1) * t * Math.exp(-x * x);
        return 0.5 * (1.0 + sign * y);
    },

    // Black-Scholes put price (assumes r=0 for simplicity)
    // Returns price as fraction of spot (e.g., 0.019 = 1.9% of spot)
    bsPutPrice(spot, strike, T, sigma) {
        if (T <= 0 || sigma <= 0) return Math.max(0, strike - spot) / spot;
        const d1 = (Math.log(spot / strike) + 0.5 * sigma * sigma * T) / (sigma * Math.sqrt(T));
        const d2 = d1 - sigma * Math.sqrt(T);
        const putPrice = strike * this.normalCDF(-d2) - spot * this.normalCDF(-d1);
        return putPrice / spot; // as fraction of spot
    },

    // Estimate implied vol for put pricing: use VIX if available, else realized vol, with crisis floor
    getImpliedVol(dateStr) {
        // VIX is the best proxy for implied vol
        const vix = DataStore.getLaggedValue('vix', dateStr, 0);
        if (vix && vix.value > 0) {
            // When buying puts in a crisis, actual skew makes OTM puts ~20-30% more expensive
            // than ATM implied vol (VIX). Apply a skew premium.
            return (vix.value / 100) * 1.25;
        }
        // Fallback: 3-month realized vol with crisis premium
        const rv = this.getRealizedVolAtDate(dateStr);
        if (rv !== null) return (rv / 100) * 1.4; // bigger premium when no VIX
        return 0.30; // conservative default
    },

    getActiveToggles() {
        const active = {};
        this.ADVANCED_TOGGLES.forEach(t => {
            const el = document.getElementById(t.id);
            active[t.id] = !!(el && el.checked);
            if (t.select) {
                const sel = document.getElementById(t.select.id);
                active[t.select.id] = sel ? parseInt(sel.value, 10) : t.select.default;
            }
        });
        return active;
    },

    // ─── Trend gate with a re-entry band ───────────────────────────────
    //
    // The plain gate is "S&P above its 200-day MA". With the band, the gate is
    // a state read at month-end closes (the newest month uses the latest close):
    //   above → below  when the close is not above the MA
    //   below → above  only when the close is more than REENTRY_BAND above the MA
    // Returns { 'YYYY-MM': { gate: +1|-1, level } }, level = close needed to re-enter.
    trendGateMap() {
        const sp = DataStore.processed.sp500 || [];
        const stamp = sp.length ? sp.length + '|' + sp[sp.length - 1].date : '';
        if (this._gateCache && this._gateCache.stamp === stamp) return this._gateCache.map;

        const map = {};
        let below = null;
        DataStore.getMonthlyValues(sp).forEach(d => {
            if (d.ma200 === null || d.ma200 === undefined) return;
            const level = d.ma200 * (1 + this.REENTRY_BAND);
            if (below === null) below = !(d.value > d.ma200);
            else if (below && d.value > level) below = false;
            else if (!below && !(d.value > d.ma200)) below = true;
            map[d.date.substring(0, 7)] = { gate: below ? -1 : 1, level };
        });
        this._gateCache = { stamp, map };
        return map;
    },

    // The trend used to pick the regime/allocation: the raw +1/-1 signal, or
    // the banded state for that month when the reentry_band toggle is on.
    gatedTrend(rawTrend, dateStr, toggles) {
        if (!toggles || !toggles.reentry_band || !dateStr) return rawTrend;
        const g = this.trendGateMap()[dateStr.substring(0, 7)];
        return g ? g.gate : rawTrend;
    },

    // ─── The leveraged strategy ────────────────────────────────────────
    //
    // Checked at each month-end close, traded the next day:
    //   normal book     60% S&P 500 + 40% 3x S&P 500
    //   defensive book  40% S&P 500 + 60% Treasuries (T-bills while known CPI inflation > 4%)
    // Defensive when the trend gate is broken and the lag-aware score is 0 or lower.
    // The reentry_band option decides which trend gate is used.
    LEVERAGED: { NORMAL: '60% S&P 500 + 40% 3x S&P 500', TBILL_ABOVE: 4 },

    leveragedDefensiveBook(dateStr) {
        const cpi = DataStore.getLaggedValue('cpi', dateStr, CONFIG.PUB_LAG.CPI);
        const inflation = cpi && cpi.inflationRate != null ? cpi.inflationRate : null;
        const safe = inflation !== null && inflation > this.LEVERAGED.TBILL_ABOVE ? 'T-bills' : 'Treasuries';
        return { book: `40% S&P 500 + 60% ${safe}`, safe, inflation };
    },

    // The strategy's reading at one S&P data point (a month-end close, or the latest close).
    leveragedDecision(point, toggles) {
        const band = !!(toggles && toggles.reentry_band);
        const rawGate = point.value > point.ma200 ? 1 : -1;
        const gate = this.gatedTrend(rawGate, point.date, toggles);
        const score = this.computeLaggedScore(point.date).score;
        const defensive = gate === -1 && score <= 0;
        const def = this.leveragedDefensiveBook(point.date);
        return {
            date: point.date, close: point.value, ma200: point.ma200,
            rel: point.value / point.ma200 - 1,
            gate, band, score, defensive,
            level: point.ma200 * (band ? 1 + this.REENTRY_BAND : 1),
            book: defensive ? def.book : this.LEVERAGED.NORMAL,
            defensiveBook: def.book, safe: def.safe, inflation: def.inflation,
        };
    },

    // Is `dateStr`, the newest close on file, the last trading day of its month? True once its last
    // weekday is over (New York time), or from 4pm on that day. A close more than one weekday short of
    // month-end is never accepted: then the month-end price is missing, not decided.
    monthIsComplete(dateStr, now = new Date()) {
        const [y, m, d] = dateStr.split('-').map(Number);
        const isWeekday = day => { const w = new Date(Date.UTC(y, m - 1, day)).getUTCDay(); return w !== 0 && w !== 6; };
        const length = new Date(Date.UTC(y, m, 0)).getUTCDate();
        let after = 0, lastWeekday = d;
        for (let k = d + 1; k <= length; k++) if (isWeekday(k)) { after++; lastWeekday = k; }
        if (after > 1) return false;       // one is allowed for an exchange holiday (Good Friday, Memorial Day)

        const p = {};
        new Intl.DateTimeFormat('en-US', { timeZone: 'America/New_York', year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', hourCycle: 'h23' })
            .formatToParts(now).forEach(x => { p[x.type] = x.value; });
        const today = `${p.year}-${p.month}-${p.day}`;
        if (today > `${dateStr.substring(0, 8)}${String(lastWeekday).padStart(2, '0')}`) return true;
        return after === 0 && today === dateStr && Number(p.hour) >= 16;
    },

    // inForce: decided at the last completed month-end close. latest: the same test at the
    // newest close, which becomes the decision if that close is the month's last.
    // decided: the newest close IS the last completed month-end, so the two are the same.
    // previous: the decision a month before the one in force.
    leveragedCall(toggles) {
        const sp = (DataStore.processed.sp500 || []).filter(d => d.ma200 !== null && d.ma200 !== undefined);
        const monthly = DataStore.getMonthlyValues(sp);
        if (monthly.length < 2) return null;
        const last = monthly.length - 1;
        const decided = this.monthIsComplete(monthly[last].date);
        const k = decided ? last : last - 1;
        const at = i => (i >= 0 ? this.leveragedDecision(monthly[i], toggles) : null);
        return { inForce: at(k), latest: at(last), previous: at(k - 1), decided };
    },

    renderLeveragedCall(signals) {
        const el = document.getElementById('strategy-call');
        if (!el) return;
        const toggles = this.getActiveToggles();
        const call = this.leveragedCall(toggles);
        if (!call) { el.innerHTML = '<p class="no-data">Load data to see the current call</p>'; return; }

        const num = v => v.toLocaleString('en-US', { maximumFractionDigits: 0 });
        const day = d => new Date(d + 'T00:00:00Z').toLocaleDateString('en-US', { month: 'short', day: 'numeric', year: 'numeric', timeZone: 'UTC' });
        const month = d => new Date(d + 'T00:00:00Z').toLocaleDateString('en-US', { month: 'long', timeZone: 'UTC' });
        const sc = v => (v > 0 ? '+' : '') + v;
        const where = d => {
            let t = `S&P ${num(d.close)}, ${Math.abs(d.rel * 100).toFixed(1)}% ${d.rel >= 0 ? 'above' : 'below'} its 200-day average (${num(d.ma200)})`;
            if (d.gate === -1 && d.rel > 0) t += ', not yet 2% above it';
            return t;
        };
        const name = d => d.defensive ? 'Defensive' : 'Levered';
        const { inForce: a, latest: b, previous, decided } = call;

        // The month whose close decides next: the one after the newest close if that month is done
        const nextMonth = decided ? month(DataStore._monthsBefore(b.date, -1)) : month(b.date);
        const nyMonth = new Intl.DateTimeFormat('en-CA', { timeZone: 'America/New_York', year: 'numeric', month: '2-digit' }).format(new Date()).substring(0, 7);
        const missing = !decided && nyMonth > b.date.substring(0, 7)
            ? `<div class="call-line call-warn">The ${month(b.date)} month-end close has not loaded yet, so this call may be out of date.</div>` : '';
        const moved = decided && previous
            ? (previous.book === a.book
                ? ` No change from the ${month(previous.date)} call.`
                : ` <strong>Changed</strong> from ${previous.book}: trade on the first trading day of ${nextMonth}.`) : '';

        let next;
        if (b.defensive) {
            next = `Back to ${this.LEVERAGED.NORMAL} when a month-end close is above <strong>${num(b.level)}</strong> (${b.band ? '200-day average + 2%' : 'the 200-day average'}), or the score is above 0.`;
        } else if (b.gate === -1) {
            next = `The trend is broken and only the score (${sc(b.score)}) keeps the book levered. It goes to ${b.defensiveBook} if the score is 0 or lower at a month-end before a close above <strong>${num(b.level)}</strong>.`;
        } else {
            next = `Goes to ${b.defensiveBook} when a month-end close is below the 200-day average (now <strong>${num(b.ma200)}</strong>) with the score at 0 or lower.`;
        }

        const nowcast = signals && signals.composite !== undefined && signals.composite !== b.score
            ? ` (${sc(signals.composite)} with nowcasts)` : '';
        const changes = a.defensive !== b.defensive
            ? ` <strong>This differs from the call in force</strong>: if it holds at the ${month(b.date)} month-end close, switch to ${b.book} the next day.` : '';
        const safeNote = (a.defensive || b.defensive) && b.inflation !== null
            ? `<div class="call-line">CPI inflation is ${b.inflation.toFixed(Math.abs(b.inflation - this.LEVERAGED.TBILL_ABOVE) < 0.1 ? 2 : 1)}% on published data; the 60% goes to T-bills instead of Treasuries while it is above ${this.LEVERAGED.TBILL_ABOVE}%.</div>` : '';
        const optionNote = b.band
            ? ''
            : '<div class="call-line call-warn">The 2% re-entry band is unticked, so this uses a plain cross of the 200-day average. The backtested strategy uses the band.</div>';

        el.innerHTML = `
            <div class="call-head">
                <h3>Leveraged Strategy: Current Call</h3>
                <span class="call-badge ${a.defensive ? 'defensive' : 'levered'}">${name(a)}</span>
            </div>
            <div class="call-hold">Hold ${a.book}</div>
            <div class="call-line">Set at the <strong>${day(a.date)}</strong> close: ${where(a)}; score ${sc(a.score)}${decided ? ` on published data${nowcast}` : ''}.${moved}</div>
            ${decided ? '' : `<div class="call-line">At the latest close (<strong>${day(b.date)}</strong>): <strong>${name(b)}</strong>. ${where(b)}; score ${sc(b.score)} on published data${nowcast}.${changes}</div>`}
            <div class="call-line">Next check: the ${nextMonth} month-end close. ${next}</div>
            ${missing}${safeNote}${optionNote}`;
    },

    // The allocation table and its note, rebuilt from the ticked options.
    renderAllocationModel(signals) {
        const body = document.getElementById('allocation-rows');
        if (!body) return;
        const toggles = this.getActiveToggles();
        const sp = DataStore.getLatest('sp500');
        const defBook = this.leveragedDefensiveBook(sp ? sp.date : new Date().toISOString().substring(0, 10)).book;
        const broken = toggles.reentry_band ? 'trend broken' : 'below 200d MA';
        const intact = toggles.reentry_band ? 'trend intact' : 'above 200d MA';
        const rows = [
            ['Composite &gt; 0', 'Bullish', 'signal-bullish', '100%', this.LEVERAGED.NORMAL],
            [`Composite ≤ 0, ${intact}`, 'Cautious', 'signal-neutral', toggles.full_100 ? '100%' : '80%', this.LEVERAGED.NORMAL],
            [`Composite ≤ 0, ${broken}`, 'Defensive', 'signal-bearish', '60%', defBook],
            [`Composite ≤ -2, ${broken}`, 'Crisis', 'signal-bearish', '40%', defBook],
        ];
        const regime = signals ? signals.regime : null;
        body.innerHTML = rows.map(r => `
            <tr class="${r[1] === regime ? 'current-row' : ''}">
                <td>${r[0]}</td>
                <td class="${r[2]}">${r[1]}${r[1] === regime ? ' <span class="now-tag">NOW</span>' : ''}</td>
                <td>${r[3]}</td>
                <td>${r[4]}</td>
            </tr>`).join('');

        const note = document.getElementById('allocation-note');
        if (!note) return;
        const parts = [];
        parts.push(toggles.reentry_band
            ? '<strong>Trend:</strong> once a month-end close is below the 200-day MA, the trend counts as broken until a month-end close is more than 2% above it (2% re-entry band).'
            : '<strong>Trend:</strong> the S&amp;P 500 against its 200-day MA (2% re-entry band off).');
        parts.push(toggles.full_100
            ? 'The 80% cautious tier is off: equity stays at 100% until the trend breaks with the score at 0 or lower.'
            : 'Equity only goes below 80% when the score is 0 or lower and the trend is broken.');
        if (toggles.put_hedge) {
            parts.push(`<strong>Put hedge:</strong> ${(this.PUT_HEDGE.PREMIUM_PCT * 100).toFixed(0)}% of the portfolio in 6-month puts about ${(this.PUT_HEDGE.STRIKE_OTM * 100).toFixed(1)}% out of the money while the score is ≤ ${toggles.put_hedge_threshold ?? 0} and the trend is broken.`);
        }
        parts.push('The leveraged strategy uses the same conditions at month-end closes on published data, so its call above can differ from the row marked NOW, which uses today\'s nowcast reading.');
        parts.push('In the backtest, z-score bands for VIX/CAPE/P/IE/allocation use only data available up to each historical point.');
        note.innerHTML = parts.join(' ');
    },

    renderRules(signals) {
        this.renderLeveragedCall(signals);
        this.renderAllocationModel(signals);
    },

    initAdvancedControls() {
        if (this.controlsInitialized) return;
        const root = document.getElementById('strategy-advanced-options');
        if (!root) return;

        root.addEventListener('change', () => {
            const signals = this.computeSignals();
            this.renderSignals(signals);
            this.renderStrategyChart();
            this.renderBacktest();
            this.renderRules(signals);
            if (typeof renderUnifiedDataTable === 'function') renderUnifiedDataTable();
        });

        const box = document.getElementById('backtest_levered');
        if (box) box.addEventListener('change', () => this.toggleLeveragedBacktest());
        const logBox = document.getElementById('backtest_log');
        if (logBox) logBox.addEventListener('change', () => this.renderBacktest());

        this.controlsInitialized = true;
    },

    // Classify using z-score: above +Nσ → bearish, below -Nσ → bullish
    classifyByZScore(value, stats) {
        if (!stats || stats.stddev === 0) return { signal: 0, z: 0 };
        const z = (value - stats.mean) / stats.stddev;
        let signal = 0;
        if (z >= CONFIG.STRATEGY.STDDEV_BEARISH) signal = -1;
        else if (z <= CONFIG.STRATEGY.STDDEV_BULLISH) signal = 1;
        return { signal, z };
    },

    // Classify Fed policy stance by comparing rate to 3 months prior,
    // cross-referenced with inflation and unemployment.
    classifyFedPolicy(currentRate, priorRate, inflationRate, unempAboveMA) {
        if (priorRate == null) return { signal: 0, stance: 'unknown' };
        const change = currentRate - priorRate;
        const isHiking = change > 0.10;
        const isCutting = change < -0.10;

        if (isHiking) {
            if (inflationRate != null && inflationRate > 2) {
                return { signal: -1, stance: `hiking (+${change.toFixed(2)}pp), inflation ${inflationRate.toFixed(1)}%` };
            }
            return { signal: 0, stance: `hiking (+${change.toFixed(2)}pp), low inflation` };
        }
        if (isCutting) {
            if (unempAboveMA) {
                return { signal: -0.5, stance: `cutting (${change.toFixed(2)}pp), unemp rising` };
            }
            return { signal: 1, stance: `cutting (${change.toFixed(2)}pp), unemp stable` };
        }
        return { signal: 0.5, stance: `holding (Δ${change.toFixed(2)}pp)` };
    },

    // Core allocation model:
    //   Composite > 0                       → 100% equity (bullish)
    //   Composite ≤ 0, above 200d           →  80% equity (cautious, trend intact)
    //   Composite ≤ 0, below 200d           →  60% equity (defensive, broken trend)
    //   Composite ≤ -2, below 200d          →  40% equity (crisis: deeply bearish + broken trend)
    // With full_100 toggle: 100% unless score triggers defensive/crisis
    scoreToAllocation(score, trend, full100 = false) {
        if (score > 0) return 1.0;
        if (trend === -1) {
            if (score <= -2) return 0.4;
            return 0.6;
        }
        return full100 ? 1.0 : 0.8;
    },

    scoreToRegime(score, trend) {
        if (score > 0) return 'Bullish';
        if (trend === -1 && score <= -2) return 'Crisis';
        if (trend === -1) return 'Defensive';
        return 'Cautious';
    },

    getRealizedVolAtDate(dateStr, monthsLookback = 3) {
        const sp = DataStore.processed.sp500 || [];
        if (sp.length === 0) return null;

        const monthly = DataStore.getMonthlyValues(sp).filter(d => d.date <= dateStr);
        const pointsNeeded = monthsLookback + 1;
        if (monthly.length < pointsNeeded) return null;

        const slice = monthly.slice(-pointsNeeded);
        const rets = [];
        for (let i = 1; i < slice.length; i++) {
            const prev = slice[i - 1].value;
            const curr = slice[i].value;
            if (prev > 0) rets.push((curr - prev) / prev);
        }
        if (rets.length < monthsLookback) return null;

        const mean = rets.reduce((s, v) => s + v, 0) / rets.length;
        const variance = rets.reduce((s, v) => s + ((v - mean) ** 2), 0) / rets.length;
        return Math.sqrt(variance) * Math.sqrt(12) * 100;
    },

    // Current signals — uses nowcast data for the most up-to-date reading
    computeSignals() {
        const signals = {};

        // 1. Trend: S&P 500 vs 200-day MA (real-time, no lag)
        const sp = DataStore.getLatest('sp500');
        if (sp && sp.ma200 !== null) {
            signals.trend = sp.value > sp.ma200 ? 1 : -1;
            signals.trendDetail = `S&P ${sp.value.toFixed(0)} ${sp.value > sp.ma200 ? '>' : '<'} MA ${sp.ma200.toFixed(0)}`;
        }

        // 2. Unemployment: below or above 12-month MA (uses nowcast if available)
        // -2 if materially above MA (≥ 0.5pp), signaling rapid deterioration
        const unemp = DataStore.getLatest('unemployment');
        if (unemp && unemp.ma12 !== null) {
            const gap = unemp.value - unemp.ma12;
            if (gap < 0) {
                signals.unemployment = 1;
            } else if (gap >= 0.5) {
                signals.unemployment = -2;
            } else {
                signals.unemployment = -1;
            }
            signals.unemploymentDetail = `${unemp.value.toFixed(1)}% ${gap < 0 ? '<' : '>'} MA ${unemp.ma12.toFixed(1)}% (gap ${gap >= 0 ? '+' : ''}${gap.toFixed(2)}pp)`;
            signals.unemploymentNowcast = !!unemp.nowcast;
        }

        // 3. Volatility regime (real-time, 5-year rolling z-score)
        const vix = DataStore.getLatest('vix');
        if (vix) {
            const vixStats = DataStore.getSeriesStatsAsOf('vix', vix.date, CONFIG.STRATEGY.VIX_ROLLING_MONTHS);
            if (vixStats) {
                const { signal, z } = this.classifyByZScore(vix.value, vixStats);
                signals.vix = signal;
                signals.vixDetail = `VIX ${vix.value.toFixed(1)} (z=${z.toFixed(2)}, μ=${vixStats.mean.toFixed(1)}, σ=${vixStats.stddev.toFixed(1)})`;
                signals.vixZ = z;
            } else {
                signals.vix = 0;
                signals.vixDetail = `VIX at ${vix.value.toFixed(1)} (no stats)`;
            }
            signals.vixValue = vix.value;
        }

        // 4. Valuation (CAPE) — full-history z-score, half weight
        const cape = DataStore.getLatest('cape');
        if (cape) {
            const capeStats = DataStore.getSeriesStats('cape');
            if (capeStats) {
                const { signal, z } = this.classifyByZScore(cape.value, capeStats);
                signals.cape = signal * 0.5;
                signals.capeDetail = `CAPE ${cape.value.toFixed(1)} (z=${z.toFixed(2)}, μ=${capeStats.mean.toFixed(1)}, σ=${capeStats.stddev.toFixed(1)}, ½ wt)`;
            } else {
                signals.cape = 0;
                signals.capeDetail = `CAPE at ${cape.value.toFixed(1)} (no stats)`;
            }
        }

        // 5. Valuation (P/IE) — full-history z-score, half weight
        const pie = DataStore.getLatest('pie');
        if (pie) {
            const pieStats = DataStore.getSeriesStats('pie');
            if (pieStats) {
                const { signal, z } = this.classifyByZScore(pie.value, pieStats);
                signals.pie = signal * 0.5;
                signals.pieDetail = `P/IE ${pie.value.toFixed(2)} (z=${z.toFixed(2)}, μ=${pieStats.mean.toFixed(2)}, σ=${pieStats.stddev.toFixed(2)}, ½ wt)`;
            } else {
                signals.pie = 0;
                signals.pieDetail = `P/IE at ${pie.value.toFixed(2)} (no stats)`;
            }
        }

        // 6. Investor allocation (uses nowcast, full-history z-score)
        const alloc = DataStore.getLatest('equityAlloc');
        if (alloc) {
            const allocStats = DataStore.getSeriesStats('equityAlloc');
            if (allocStats) {
                const { signal, z } = this.classifyByZScore(alloc.value, allocStats);
                signals.allocation = signal;
                signals.allocationDetail = `Allocation ${alloc.value.toFixed(1)}% (z=${z.toFixed(2)}, μ=${allocStats.mean.toFixed(1)}%, σ=${allocStats.stddev.toFixed(1)}%)`;
            } else {
                signals.allocation = 0;
                signals.allocationDetail = `Allocation at ${alloc.value.toFixed(1)}% (no stats)`;
            }
            signals.allocationNowcast = !!alloc.nowcast;
        }

        // 7. Yield curve: 10Y-2Y spread (real-time, no lag)
        const yc = DataStore.getLatest('yieldCurve');
        if (yc) {
            signals.yieldCurve = yc.value > CONFIG.STRATEGY.YIELD_CURVE_INVERSION ? 1 : -1;
            signals.yieldCurveDetail = `10Y-2Y spread at ${yc.value.toFixed(2)}%`;
        }

        // 8. Fed policy stance (real-time daily effective rate, cross-referenced
        //    with inflation + unemployment). The prior-rate lookback is DATE-based
        //    (3 months), not index-based, so it is correct for daily data.
        const latestFed = DataStore.getLatest('fedFunds');
        if (latestFed) {
            const prior = DataStore.getLaggedValue('fedFunds', latestFed.date, 3);
            const inflRate = (DataStore.getLatest('cpi') || {}).inflationRate;
            const unempData = DataStore.getLatest('unemployment');
            const unempRising = unempData && unempData.ma12 !== null && unempData.value > unempData.ma12;
            const { signal, stance } = this.classifyFedPolicy(
                latestFed.value, prior ? prior.value : null, inflRate, unempRising
            );
            signals.fedPolicy = signal;
            signals.fedPolicyDetail = `Fed Funds ${latestFed.value.toFixed(2)}% (as of ${latestFed.date}): ${stance}`;
        }

        // Composite score — CAPE/PIE half weight is baked into signal values (±0.5)
        const components = ['trend', 'unemployment', 'vix', 'cape', 'pie', 'allocation', 'yieldCurve', 'fedPolicy'];
        const validSignals = components.filter(c => signals[c] !== undefined);
        signals.composite = validSignals.reduce((sum, c) => sum + signals[c], 0);
        signals.maxPossible = validSignals.length;

        const rawTrend = signals.trend ?? 0;
        const toggles = this.getActiveToggles();
        // Regime/allocation gate: the raw trend, or the banded state (reentry_band toggle).
        // The trend signal inside the composite stays raw either way.
        const trendSignal = this.gatedTrend(rawTrend, sp ? sp.date : null, toggles);
        const baseAlloc = this.scoreToAllocation(signals.composite, trendSignal, toggles.full_100);
        const realizedVol = sp ? this.getRealizedVolAtDate(sp.date) : null;
        const context = {
            score: signals.composite,
            trend: trendSignal,
            vixValue: signals.vixValue ?? null,
            vixZ: signals.vixZ ?? null,
            realizedVol,
            capeSignal: signals.cape,
            pieSignal: signals.pie,
        };
        signals.regime = this.scoreToRegime(signals.composite, trendSignal);
        signals.trendGate = trendSignal;
        signals.equityPctBase = Math.round(this.scoreToAllocation(signals.composite, rawTrend, false) * 100);
        signals.equityPct = Math.round(baseAlloc * 100);
        signals.adjustmentNotes = [];
        signals.realizedVol = realizedVol;

        if (toggles.reentry_band && sp && trendSignal === -1) {
            const g = this.trendGateMap()[sp.date.substring(0, 7)];
            if (g) {
                const fmt = v => v.toLocaleString(undefined, { maximumFractionDigits: 0 });
                signals.adjustmentNotes.push(rawTrend === 1
                    ? `2% re-entry band: the S&P (${fmt(sp.value)}) is back above its 200-day MA but not yet 2% above it, so the trend still counts as broken. Re-entry needs a month-end close above ${fmt(g.level)}.`
                    : `2% re-entry band: re-entry needs a month-end close above ${fmt(g.level)} (200-day MA + 2%).`);
            }
        }

        // Put hedge recommendation for current signals
        const putThreshold = toggles.put_hedge_threshold ?? 0;
        if (toggles.put_hedge && signals.composite <= putThreshold && trendSignal === -1) {
            const vol = sp ? this.getImpliedVol(sp.date) : 0.35;
            const strike = sp ? sp.value * (1 - this.PUT_HEDGE.STRIKE_OTM) : 0;
            const putCost = this.bsPutPrice(1, 1 - this.PUT_HEDGE.STRIKE_OTM, this.PUT_HEDGE.TENOR_MONTHS / 12, vol);
            signals.adjustmentNotes.push(
                `Crisis put hedge: buy 6mo puts at ~${strike.toFixed(0)} strike (${(this.PUT_HEDGE.STRIKE_OTM * 100).toFixed(1)}% OTM), ` +
                `est. cost ${(putCost * 100).toFixed(1)}% of notional (vol ${(vol * 100).toFixed(0)}%), ` +
                `allocate ${(this.PUT_HEDGE.PREMIUM_PCT * 100).toFixed(0)}% of portfolio`
            );
        }

        return signals;
    },

    renderSignals(signals) {
        const container = document.getElementById('current-signals');
        if (!container) return;

        const items = [
            { name: 'Trend (200-Day MA)', value: signals.trend, detail: signals.trendDetail, nowcast: false },
            { name: 'Unemployment Trend', value: signals.unemployment, detail: signals.unemploymentDetail, nowcast: signals.unemploymentNowcast },
            { name: 'Volatility Regime', value: signals.vix, detail: signals.vixDetail, nowcast: false },
            { name: 'Valuation (CAPE)', value: signals.cape, detail: signals.capeDetail, nowcast: false },
            { name: 'Valuation (P/IE)', value: signals.pie, detail: signals.pieDetail, nowcast: false },
            { name: 'Investor Allocation', value: signals.allocation, detail: signals.allocationDetail, nowcast: signals.allocationNowcast },
            { name: 'Yield Curve', value: signals.yieldCurve, detail: signals.yieldCurveDetail, nowcast: false },
            { name: 'Fed Policy', value: signals.fedPolicy, detail: signals.fedPolicyDetail, nowcast: false },
        ];

        let html = '';
        items.forEach(item => {
            if (item.value === undefined) return;
            const cls = item.value > 0 ? 'positive' : item.value < 0 ? 'negative' : 'neutral';
            const label = item.value > 0 ? `+${item.value}` : String(item.value);
            const badge = item.nowcast ? ' <span class="nowcast-badge">NOWCAST</span>' : '';
            html += `
                <div class="signal-row">
                    <span>${item.name}${badge}</span>
                    <span class="signal-value ${cls}" title="${item.detail || ''}">${label}</span>
                </div>`;
        });

        const compositeClass = signals.composite > 0 ? 'positive' : signals.composite < 0 ? 'negative' : 'neutral';
        html += `
            <div class="composite-score">
                <span>Composite: ${signals.regime}</span>
                <span class="signal-value ${compositeClass}">${signals.composite > 0 ? '+' : ''}${signals.composite}</span>
            </div>
            <div class="signal-row">
                <span>Target Equity (base)</span>
                <span class="signal-value neutral">${signals.equityPctBase}%</span>
            </div>
            <div class="signal-row">
                <span>Target Equity (with toggles)</span>
                <span class="signal-value positive">${signals.equityPct}%</span>
            </div>`;

        if (signals.realizedVol !== null) {
            html += `
                <div class="signal-row">
                    <span>3m Realized Vol (ann.)</span>
                    <span class="signal-value neutral">${signals.realizedVol.toFixed(1)}%</span>
                </div>`;
        }

        if (signals.adjustmentNotes && signals.adjustmentNotes.length > 0) {
            html += '<div class="strategy-notes">' + signals.adjustmentNotes.map(n => `<div>• ${n}</div>`).join('') + '</div>';
        }

        container.innerHTML = html;
    },

    // Compute a single signal score at a given date using lagged data
    // This is what an investor would have actually known at `dateStr`
    computeLaggedScore(dateStr) {
        // Cache stats lookups (computed once per backtest run).
        // For backtest correctness, each historical point uses only data
        // available up to that point — no look-ahead bias.
        if (!this._backtestStats) {
            this._backtestStats = {
                // Expanding-window stats for full-history metrics
                alloc: DataStore.buildRollingStatsLookup('equityAlloc', 0),
                cape: DataStore.buildRollingStatsLookup('cape', 0),
                pie: DataStore.buildRollingStatsLookup('pie', 0),
                // Rolling 5-year window for VIX (regime-adaptive)
                vixRolling: DataStore.buildRollingStatsLookup('vix', CONFIG.STRATEGY.VIX_ROLLING_MONTHS),
            };
        }
        let score = 0;
        let count = 0;

        const context = {
            score: 0,
            trend: undefined,
            vixValue: null,
            vixZ: null,
            realizedVol: this.getRealizedVolAtDate(dateStr),
            capeSignal: undefined,
            pieSignal: undefined,
        };

        // 1. S&P 500 trend (0 month lag — real-time)
        const sp = DataStore.getLaggedValue('sp500', dateStr, CONFIG.PUB_LAG.SP500);
        if (sp && sp.ma200 !== null) {
            const s = sp.value > sp.ma200 ? 1 : -1;
            score += s;
            context.trend = s;
            count++;
        }

        // 2. Unemployment (1 month lag) — -2 if materially above MA (≥ 0.5pp)
        const unemp = DataStore.getLaggedValue('unemployment', dateStr, CONFIG.PUB_LAG.UNEMPLOYMENT);
        if (unemp && unemp.ma12 !== null) {
            const gap = unemp.value - unemp.ma12;
            score += gap < 0 ? 1 : (gap >= 0.5 ? -2 : -1);
            count++;
        }

        // 3. VIX (0 month lag — 5-year rolling z-score, expanding bands)
        const vix = DataStore.getLaggedValue('vix', dateStr, CONFIG.PUB_LAG.VIX);
        if (vix) {
            const vixStats = this._backtestStats.vixRolling[vix.date.substring(0, 7)];
            if (vixStats) {
                const { signal, z } = this.classifyByZScore(vix.value, vixStats);
                score += signal;
                context.vixZ = z;
            }
            context.vixValue = vix.value;
            count++;
        }

        // 4. CAPE (2 month lag — half weight, expanding-history z-score)
        const cape = DataStore.getLaggedValue('cape', dateStr, CONFIG.PUB_LAG.CAPE);
        if (cape) {
            const capeStats = this._backtestStats.cape[cape.date.substring(0, 7)];
            if (capeStats) {
                const { signal } = this.classifyByZScore(cape.value, capeStats);
                score += signal * 0.5;
                context.capeSignal = signal;
            }
            count++;
        }

        // 5. P/IE (2 month lag — half weight, expanding-history z-score)
        const pieLag = CONFIG.PUB_LAG.PIE ?? CONFIG.PUB_LAG.CAPE;
        const pie = DataStore.getLaggedValue('pie', dateStr, pieLag);
        if (pie) {
            const pieStats = this._backtestStats.pie[pie.date.substring(0, 7)];
            if (pieStats) {
                const { signal } = this.classifyByZScore(pie.value, pieStats);
                score += signal * 0.5;
                context.pieSignal = signal;
            }
            count++;
        }

        // 6. Equity allocation (1 month lag — expanding-history z-score)
        const alloc = DataStore.getLaggedValue('equityAlloc', dateStr, CONFIG.PUB_LAG.EQUITY_ALLOC);
        if (alloc) {
            const allocStats = this._backtestStats.alloc[alloc.date.substring(0, 7)];
            if (allocStats) {
                const { signal } = this.classifyByZScore(alloc.value, allocStats);
                score += signal;
            }
            count++;
        }

        // 7. Yield curve (0 month lag — real-time)
        const yc = DataStore.getLaggedValue('yieldCurve', dateStr, CONFIG.PUB_LAG.YIELD_CURVE);
        if (yc) {
            score += yc.value > CONFIG.STRATEGY.YIELD_CURVE_INVERSION ? 1 : -1;
            count++;
        }

        // 8. Fed policy (real-time daily rate — direction + macro context)
        const fed = DataStore.getLaggedValue('fedFunds', dateStr, CONFIG.PUB_LAG.FED_FUNDS);
        if (fed) {
            const fedPrior = DataStore.getLaggedValue('fedFunds', dateStr, CONFIG.PUB_LAG.FED_FUNDS + 3);
            const cpiLag = DataStore.getLaggedValue('cpi', dateStr, CONFIG.PUB_LAG.CPI);
            const unempLag = DataStore.getLaggedValue('unemployment', dateStr, CONFIG.PUB_LAG.UNEMPLOYMENT);
            const unempRising = unempLag && unempLag.ma12 !== null && unempLag.value > unempLag.ma12;
            const inflRate = cpiLag ? cpiLag.inflationRate : null;
            const { signal } = this.classifyFedPolicy(
                fed.value, fedPrior ? fedPrior.value : null, inflRate, unempRising
            );
            score += signal;
            count++;
        }

        context.score = score;
        return { score, count, context };
    },

    renderStrategyChart() {
        this._backtestStats = null; // clear cache so stats recompute fresh
        const sp = DataStore.processed.sp500;
        if (!sp || sp.length === 0) return;

        const monthly = DataStore.getMonthlyValues(sp);
        const timeline = [];

        monthly.forEach(d => {
            const { score, count } = this.computeLaggedScore(d.date);
            if (count > 0) timeline.push({ date: d.date, score, price: d.value, nowcast: false });
        });

        if (timeline.length === 0) return;

        // The tip of the line uses nowcast (freshest) data so the most recent
        // score matches the Current Signals card. Historical points stay
        // lag-aware (no look-ahead) for backtest integrity.
        const current = this.computeSignals();
        if (typeof current.composite === 'number') {
            const last = timeline[timeline.length - 1];
            last.score = current.composite;
            last.nowcast = true;
        }

        Charts.destroy('chart-strategy');
        const ctx = document.getElementById('chart-strategy').getContext('2d');

        Charts.instances['chart-strategy'] = new Chart(ctx, {
            type: 'line',
            data: {
                labels: timeline.map(d => d.date),
                datasets: [
                    {
                        label: 'Composite Score (lag-aware; latest = nowcast)',
                        data: timeline.map(d => d.score),
                        borderColor: CONFIG.COLORS.yellow,
                        backgroundColor: CONFIG.tint('yellow', 0.15),   // one fill color: the area cannot change color at zero
                        fill: true,
                        borderWidth: 2,
                        pointRadius: timeline.map(d => d.nowcast ? 4 : 0),
                        pointBackgroundColor: timeline.map(d => d.nowcast ? CONFIG.COLORS.nowcast : 'transparent'),
                        pointBorderColor: timeline.map(d => d.nowcast ? CONFIG.COLORS.nowcast : 'transparent'),
                        stepped: true,
                        yAxisID: 'y',
                    },
                    {
                        label: 'S&P 500',
                        data: timeline.map(d => d.price),
                        borderColor: CONFIG.COLORS.blue,
                        borderWidth: 1.5,
                        pointRadius: 0,
                        tension: 0.1,
                        yAxisID: 'y1',
                    },
                ],
            },
            options: {
                ...Charts.getBaseOptions(),
                scales: {
                    x: { ...CONFIG.CHART_DEFAULTS.scales.x },
                    y: {
                        ...CONFIG.CHART_DEFAULTS.scales.y,
                        position: 'left',
                        title: { display: true, text: 'Composite Score', color: CONFIG.COLORS.muted, font: { size: 11 } },
                    },
                    y1: {
                        ...CONFIG.CHART_DEFAULTS.scales.y,
                        position: 'right',
                        grid: { drawOnChartArea: false },
                        title: { display: true, text: 'S&P 500', color: CONFIG.COLORS.muted, font: { size: 11 } },
                    },
                },
            },
        });
    },

    // Ticking the box near the chart swaps the composite model for the leveraged strategy.
    async toggleLeveragedBacktest() {
        const box = document.getElementById('backtest_levered');
        const status = document.getElementById('backtest-mode-status');
        status.textContent = '';
        if (box.checked && !DataStore.backtestExtras) {
            box.disabled = true;
            status.textContent = 'Loading dividend and Treasury data...';
            try {
                await DataStore.loadBacktestExtras();
                status.textContent = '';
            } catch (err) {
                box.checked = false;
                console.error('Leveraged backtest data:', err);
                status.textContent = 'Could not load the dividend and Treasury data this backtest needs. Try again in a minute.';
            }
            box.disabled = false;
        }
        this.renderBacktest();
    },

    renderBacktest() {
        const sp = DataStore.processed.sp500;
        if (!sp || sp.length === 0) return;

        const toggles = this.getActiveToggles();
        const box = document.getElementById('backtest_levered');
        const levered = !!(box && box.checked && DataStore.backtestExtras);
        const log = !!document.getElementById('backtest_log')?.checked;
        const bt = levered ? Backtest.runLeveraged(toggles, DataStore.backtestExtras) : Backtest.runComposite(toggles);
        if (!bt) return;
        const name = levered ? 'Leveraged strategy' : 'Strategy';
        const points = Backtest.monthEnds(bt.dates);

        Charts.destroy('chart-backtest');
        const ctx = document.getElementById('chart-backtest').getContext('2d');

        Charts.instances['chart-backtest'] = new Chart(ctx, {
            type: 'line',
            data: {
                labels: points.map(i => bt.dates[i]),
                datasets: [
                    {
                        label: `${name} ($10k)`,
                        data: points.map(i => bt.strat[i]),
                        borderColor: CONFIG.COLORS.green,
                        borderWidth: 2,
                        pointRadius: 0,
                        tension: 0.1,
                    },
                    {
                        label: levered ? 'Buy & Hold with dividends ($10k)' : 'Buy & Hold ($10k)',
                        data: points.map(i => bt.bench[i]),
                        borderColor: CONFIG.COLORS.blue,
                        borderWidth: 2,
                        pointRadius: 0,
                        tension: 0.1,
                    },
                ],
            },
            options: {
                ...Charts.getBaseOptions(),
                plugins: {
                    ...CONFIG.CHART_DEFAULTS.plugins,
                    title: {
                        display: true,
                        text: `${levered ? 'Leveraged Strategy' : 'Lag-Aware Backtest: Strategy'} vs Buy & Hold (starting $10,000${log ? ', log scale' : ''})`,
                        color: CONFIG.COLORS.white,
                        font: { size: 13, weight: '600' },
                    },
                },
                scales: {
                    x: { ...CONFIG.CHART_DEFAULTS.scales.x },
                    y: {
                        ...CONFIG.CHART_DEFAULTS.scales.y,
                        type: log ? 'logarithmic' : 'linear',
                        title: { display: true, text: 'Portfolio Value ($)', color: CONFIG.COLORS.muted, font: { size: 11 } },
                        ticks: {
                            color: CONFIG.COLORS.muted,
                            font: { size: 10 },
                            // On the log scale label only 1, 2 and 5 times a power of ten
                            callback: v => (log && ![1, 2, 5].includes(Math.round(v / 10 ** Math.floor(Math.log10(v) + 1e-9) * 100) / 100)
                                ? null : '$' + v.toLocaleString(undefined, { maximumFractionDigits: 0 })),
                        },
                    },
                },
            },
        });

        const a = Backtest.lineMetrics(bt.dates, bt.strat, bt.cash);
        const b = Backtest.lineMetrics(bt.dates, bt.bench, bt.cash);
        this.renderStats(a, b, toggles, levered);
        Backtest.renderDetails(bt, a, b, name);
    },

    renderStats(a, b, toggles, levered) {
        const container = document.getElementById('strategy-stats');
        if (!container) return;

        const on = this.ADVANCED_TOGGLES.filter(t => toggles[t.id] && (!levered || t.id === 'reentry_band')).map(t => t.label);
        const usd = v => '$' + v.toLocaleString(undefined, { maximumFractionDigits: 0 });
        const C = CONFIG.COLORS;
        const card = (label, value, color) => `
            <div class="stat-card">
                <div class="stat-label">${label}</div>
                <div class="stat-value"${color ? ` style="color: ${color}"` : ''}>${value}</div>
            </div>`;
        container.innerHTML = [
            card('Strategy CAGR', `${(a.cagr * 100).toFixed(1)}%`, C.green),
            card('Buy & Hold CAGR', `${(b.cagr * 100).toFixed(1)}%`, C.blue),
            card('Strategy Max DD', `${(-a.maxDD * 100).toFixed(1)}%`, C.red),
            card('Buy & Hold Max DD', `${(-b.maxDD * 100).toFixed(1)}%`, C.red),
            card('Strategy Final Value', usd(a.final)),
            card('Buy & Hold Final Value', usd(b.final)),
        ].join('') + `
            <p class="lag-note">${levered
                ? 'Leveraged strategy: decided at each month-end close and traded at the next close. Both lines include dividends, so Buy &amp; Hold is higher here than in the standard backtest. Costs included: 0.91% a year for the 3x fund, borrowing at fed funds + 0.75%, and 0.05% per trade. The 3x fund and 10-year Treasuries are simulated. Taxes are not included. This starts in 1992, so it misses the October 1987 crash, when the strategy\'s worst drawdown in the full 1962 study was −55%.'
                : 'Standard backtest: S&amp;P 500 price only, so dividends are left out of both lines and uninvested cash earns nothing.'}</p>
            <p class="lag-note">Scores use publication-lagged data: S&P/VIX/yield curve/Fed Funds real-time, unemployment 1mo, CPI 2mo, allocation 1mo, CAPE/P-IE 2mo.</p>
            <p class="lag-note">Options applied: ${on.length ? on.join(' | ') : 'None'}${levered ? '. "100% when not reducing" and the put hedge do not apply to the leveraged strategy' : ''}</p>`;
    },
};
