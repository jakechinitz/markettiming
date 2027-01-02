// Chart rendering module
const Charts = {
    instances: {},

    destroy(id) {
        if (this.instances[id]) {
            this.instances[id].destroy();
            delete this.instances[id];
        }
    },

    destroyAll() {
        Object.keys(this.instances).forEach(id => this.destroy(id));
    },

    getBaseOptions(overrides = {}) {
        return JSON.parse(JSON.stringify({
            ...CONFIG.CHART_DEFAULTS,
            ...overrides,
        }));
    },

    renderAllCharts() {
        this.destroyAll();
        this.renderEquityAllocation();
        this.renderAllocationScatter();
        this.renderCAPE();
        this.renderPIE();
        this.renderUnemployment();
        this.renderSP500();
        this.renderCPI();
        this.renderVIX();
        this.renderYieldCurve();
    },

    // Build datasets for moving mean / ±1σ bands aligned with `data` (one value per data point).
    // Uses DataStore.buildRollingStatsLookup with the given window (0 = expanding history).
    // Returns three datasets: mean (gray), bullish band (-1σ, green), bearish band (+1σ, red).
    buildBandDatasets(data, seriesName, windowMonths, formatter = v => v) {
        const lookup = DataStore.buildRollingStatsLookup(seriesName, windowMonths);
        const meanArr = [], lowArr = [], highArr = [];
        for (const d of data) {
            const stats = lookup[d.date.substring(0, 7)];
            if (stats) {
                meanArr.push(stats.mean);
                lowArr.push(stats.mean + CONFIG.STRATEGY.STDDEV_BULLISH * stats.stddev);
                highArr.push(stats.mean + CONFIG.STRATEGY.STDDEV_BEARISH * stats.stddev);
            } else {
                meanArr.push(null); lowArr.push(null); highArr.push(null);
            }
        }
        // Find latest non-null values for legend labels
        const lastIdx = (arr) => { for (let i = arr.length - 1; i >= 0; i--) if (arr[i] != null) return i; return -1; };
        const li = lastIdx(meanArr);
        const meanLbl = li >= 0 ? formatter(meanArr[li]) : '—';
        const lowLbl = li >= 0 ? formatter(lowArr[li]) : '—';
        const highLbl = li >= 0 ? formatter(highArr[li]) : '—';
        return [
            {
                label: `Bullish -1σ (now ${lowLbl})`,
                data: lowArr,
                borderColor: CONFIG.COLORS.green,
                borderWidth: 1,
                borderDash: [5, 5],
                pointRadius: 0,
                fill: false,
                tension: 0,
            },
            {
                label: `Mean (now ${meanLbl})`,
                data: meanArr,
                borderColor: CONFIG.COLORS.gray,
                borderWidth: 1,
                borderDash: [3, 3],
                pointRadius: 0,
                fill: false,
                tension: 0,
            },
            {
                label: `Bearish +1σ (now ${highLbl})`,
                data: highArr,
                borderColor: CONFIG.COLORS.red,
                borderWidth: 1,
                borderDash: [5, 5],
                pointRadius: 0,
                fill: false,
                tension: 0,
            },
        ];
    },

    // Helper: split data into confirmed and nowcast segments for a dual-line look
    splitNowcast(data) {
        const lastConfirmedIdx = data.reduce((acc, d, i) => d.nowcast ? acc : i, -1);
        const confirmed = data.map((d, i) => i <= lastConfirmedIdx ? d.value : null);
        // Overlap by 1 point so the lines connect
        const nowcast = data.map((d, i) => {
            if (i >= lastConfirmedIdx && d.nowcast) return d.value;
            if (i === lastConfirmedIdx) return d.value; // bridge point
            return null;
        });
        const hasNowcast = data.some(d => d.nowcast);
        return { confirmed, nowcast, hasNowcast };
    },

    nowcastStyle(data, label = 'Nowcast') {
        return {
            label,
            data,
            borderColor: CONFIG.COLORS.nowcastLine,
            borderWidth: 1.5,
            borderDash: [4, 4],
            pointRadius: Array.isArray(data) ? data.map(v => (v === null ? 0 : 2)) : 2,
            pointHoverRadius: 3,
            pointBackgroundColor: CONFIG.COLORS.nowcastLine,
            pointBorderWidth: 0,
            tension: 0.25,
            fill: false,
        };
    },

    renderEquityAllocation() {
        const data = DataStore.processed.equityAlloc;
        if (!data || data.length === 0) return;

        this.destroy('chart-allocation');
        const ctx = document.getElementById('chart-allocation').getContext('2d');

        const { confirmed, nowcast, hasNowcast } = this.splitNowcast(data);
        const datasets = [{
            label: 'Equity Allocation (%)',
            data: confirmed,
            borderColor: CONFIG.COLORS.blue,
            backgroundColor: CONFIG.tint('blue', 0.1),
            fill: true,
            borderWidth: 2,
            pointRadius: 0,
            tension: 0.3,
        }];
        if (hasNowcast) {
            datasets.push(this.nowcastStyle(nowcast, 'Nowcast'));
        }
        // Moving expanding-history bands (same as backtest uses)
        datasets.push(...this.buildBandDatasets(data, 'equityAlloc', 0, v => `${v.toFixed(1)}%`));

        this.instances['chart-allocation'] = new Chart(ctx, {
            type: 'line',
            data: {
                labels: data.map(d => d.date),
                datasets,
            },
            options: {
                ...this.getBaseOptions(),
                scales: {
                    x: { ...CONFIG.CHART_DEFAULTS.scales.x },
                    y: {
                        ...CONFIG.CHART_DEFAULTS.scales.y,
                        title: { display: true, text: 'Equity Allocation (%)', color: CONFIG.COLORS.muted, font: { size: 11 } },
                    },
                },
            },
        });
    },

    renderAllocationScatter() {
        const data = DataStore.processed.equityAlloc;
        if (!data || data.length === 0) return;

        this.destroy('chart-allocation-scatter');
        const ctx = document.getElementById('chart-allocation-scatter').getContext('2d');

        // Build scatter: allocation vs subsequent 10-year return (approximated)
        // We need S&P 500 data for returns
        const sp = DataStore.processed.sp500;
        if (!sp || sp.length === 0) return;

        const spLookup = {};
        sp.forEach(d => { spLookup[d.date.substring(0, 7)] = d.value; });

        const scatterData = [];
        data.forEach(d => {
            const dateKey = d.date.substring(0, 7);
            const spNow = spLookup[dateKey];
            // Look 10 years ahead
            const futureDate = new Date(d.date);
            futureDate.setFullYear(futureDate.getFullYear() + 10);
            const futureKey = futureDate.toISOString().substring(0, 7);
            const spFuture = spLookup[futureKey];
            if (spNow && spFuture && spNow > 0) {
                const annReturn = (Math.pow(spFuture / spNow, 1 / 10) - 1) * 100;
                scatterData.push({ x: d.value, y: annReturn });
            }
        });

        if (scatterData.length === 0) return;

        this.instances['chart-allocation-scatter'] = new Chart(ctx, {
            type: 'scatter',
            data: {
                datasets: [{
                    label: 'Equity Alloc vs Future 10yr Return',
                    data: scatterData,
                    backgroundColor: CONFIG.COLORS.blue,
                    pointRadius: 3,
                    pointHoverRadius: 5,
                }],
            },
            options: {
                ...this.getBaseOptions(),
                scales: {
                    x: {
                        type: 'linear',
                        grid: { color: CONFIG.COLORS.gridLineLight, drawBorder: false },
                        ticks: { color: CONFIG.COLORS.muted, font: { size: 10 } },
                        title: { display: true, text: 'Equity Allocation (%)', color: CONFIG.COLORS.muted, font: { size: 11 } },
                    },
                    y: {
                        grid: { color: CONFIG.COLORS.gridLineLight, drawBorder: false },
                        ticks: { color: CONFIG.COLORS.muted, font: { size: 10 }, callback: v => v.toFixed(1) + '%' },
                        title: { display: true, text: 'Subsequent 10yr Ann. Return (%)', color: CONFIG.COLORS.muted, font: { size: 11 } },
                    },
                },
            },
        });
    },

    renderCAPE() {
        const data = DataStore.processed.cape;
        if (!data || data.length === 0) return;

        this.destroy('chart-cape');
        const ctx = document.getElementById('chart-cape').getContext('2d');

        const hasShiller = (DataStore.raw.shiller || []).length > 0;
        const { confirmed, nowcast, hasNowcast } = this.splitNowcast(data);
        const datasets = [{
            label: hasShiller ? 'Shiller CAPE (PE10)' : 'CAPE Ratio (approx)',
            data: confirmed,
            borderColor: CONFIG.COLORS.purple,
            backgroundColor: CONFIG.tint('purple', 0.1),
            fill: true,
            borderWidth: 2,
            pointRadius: 0,
            tension: 0.3,
        }];
        if (hasNowcast) {
            datasets.push(this.nowcastStyle(nowcast, 'Nowcast'));
        }
        // Moving expanding-history bands (cheap = mean-1σ, expensive = mean+1σ)
        datasets.push(...this.buildBandDatasets(data, 'cape', 0, v => v.toFixed(1)));

        this.instances['chart-cape'] = new Chart(ctx, {
            type: 'line',
            data: {
                labels: data.map(d => d.date),
                datasets,
            },
            options: {
                ...this.getBaseOptions(),
                scales: {
                    x: { ...CONFIG.CHART_DEFAULTS.scales.x },
                    y: {
                        ...CONFIG.CHART_DEFAULTS.scales.y,
                        title: { display: true, text: 'CAPE Ratio', color: CONFIG.COLORS.muted, font: { size: 11 } },
                    },
                },
            },
        });
    },

    renderPIE() {
        const data = DataStore.processed.pie;
        if (!data || data.length === 0) return;

        this.destroy('chart-pie');
        const ctx = document.getElementById('chart-pie').getContext('2d');

        const { confirmed, nowcast, hasNowcast } = this.splitNowcast(data);
        const datasets = [{
            label: 'P/IE (Integrated Equity)',
            data: confirmed,
            borderColor: CONFIG.COLORS.orange,
            backgroundColor: CONFIG.tint('orange', 0.1),
            fill: true,
            borderWidth: 2,
            pointRadius: 0,
            tension: 0.3,
        }];
        if (hasNowcast) {
            datasets.push(this.nowcastStyle(nowcast, 'Estimated (recent)'));
        }
        // Moving expanding-history bands (cheap = mean-1σ, expensive = mean+1σ)
        datasets.push(...this.buildBandDatasets(data, 'pie', 0, v => v.toFixed(2)));

        this.instances['chart-pie'] = new Chart(ctx, {
            type: 'line',
            data: {
                labels: data.map(d => d.date),
                datasets,
            },
            options: {
                ...this.getBaseOptions(),
                scales: {
                    x: { ...CONFIG.CHART_DEFAULTS.scales.x },
                    y: {
                        ...CONFIG.CHART_DEFAULTS.scales.y,
                        title: { display: true, text: 'P/IE Ratio', color: CONFIG.COLORS.muted, font: { size: 11 } },
                    },
                },
            },
        });
    },

    renderUnemployment() {
        const data = DataStore.processed.unemployment;
        if (!data || data.length === 0) return;

        this.destroy('chart-unemployment');
        const ctx = document.getElementById('chart-unemployment').getContext('2d');

        const { confirmed, nowcast, hasNowcast } = this.splitNowcast(data);
        const datasets = [
            {
                label: 'Unemployment Rate (%)',
                data: confirmed,
                borderColor: CONFIG.COLORS.blue,
                borderWidth: 2,
                pointRadius: 0,
                tension: 0.2,
            },
            {
                label: '12-Month MA',
                data: data.map(d => d.ma12),
                borderColor: CONFIG.COLORS.red,
                borderWidth: 1.5,
                borderDash: [5, 5],
                pointRadius: 0,
                tension: 0.2,
            },
        ];
        if (hasNowcast) {
            datasets.push(this.nowcastStyle(nowcast, 'Nowcast'));
        }

        this.instances['chart-unemployment'] = new Chart(ctx, {
            type: 'line',
            data: {
                labels: data.map(d => d.date),
                datasets,
            },
            options: {
                ...this.getBaseOptions(),
                scales: {
                    x: { ...CONFIG.CHART_DEFAULTS.scales.x },
                    y: {
                        ...CONFIG.CHART_DEFAULTS.scales.y,
                        title: { display: true, text: 'Rate (%)', color: CONFIG.COLORS.muted, font: { size: 11 } },
                    },
                },
            },
        });
    },

    renderSP500() {
        const data = DataStore.processed.sp500;
        if (!data || data.length === 0) return;

        this.destroy('chart-sp500');
        const ctx = document.getElementById('chart-sp500').getContext('2d');

        this.instances['chart-sp500'] = new Chart(ctx, {
            type: 'line',
            data: {
                labels: data.map(d => d.date),
                datasets: [
                    {
                        label: 'S&P 500',
                        data: data.map(d => d.value),
                        borderColor: CONFIG.COLORS.blue,
                        borderWidth: 2,
                        pointRadius: 0,
                        tension: 0.1,
                    },
                    {
                        label: '200-Day MA',
                        data: data.map(d => d.ma200),
                        borderColor: CONFIG.COLORS.yellow,
                        borderWidth: 1.5,
                        borderDash: [5, 5],
                        pointRadius: 0,
                        tension: 0.1,
                    },
                ],
            },
            options: {
                ...this.getBaseOptions(),
                scales: {
                    x: { ...CONFIG.CHART_DEFAULTS.scales.x },
                    y: {
                        ...CONFIG.CHART_DEFAULTS.scales.y,
                        title: { display: true, text: 'Price', color: CONFIG.COLORS.muted, font: { size: 11 } },
                    },
                },
            },
        });
    },

    renderCPI() {
        const data = DataStore.processed.cpi;
        if (!data || data.length === 0) return;

        // Show only inflation rate (YoY) — remap value to inflationRate for splitNowcast
        const inflData = data
            .filter(d => d.inflationRate !== null)
            .map(d => ({ ...d, value: d.inflationRate }));

        this.destroy('chart-cpi');
        const ctx = document.getElementById('chart-cpi').getContext('2d');

        const { confirmed, nowcast, hasNowcast } = this.splitNowcast(inflData);
        const datasets = [{
            label: 'YoY Inflation Rate (%)',
            data: confirmed,
            borderColor: CONFIG.COLORS.cyan,
            backgroundColor: inflData.map(d => d.inflationRate >= 0 ? CONFIG.tint('red', 0.1) : CONFIG.tint('green', 0.1)),
            fill: true,
            borderWidth: 2,
            pointRadius: 0,
            tension: 0.2,
        }];
        if (hasNowcast) {
            datasets.push(this.nowcastStyle(nowcast, 'Nowcast'));
        }

        this.instances['chart-cpi'] = new Chart(ctx, {
            type: 'line',
            data: {
                labels: inflData.map(d => d.date),
                datasets,
            },
            options: {
                ...this.getBaseOptions(),
                plugins: {
                    ...CONFIG.CHART_DEFAULTS.plugins,
                    annotation: {
                        annotations: {
                            zero: {
                                type: 'line',
                                yMin: 0,
                                yMax: 0,
                                borderColor: CONFIG.COLORS.gray,
                                borderWidth: 1,
                            },
                            target: {
                                type: 'line',
                                yMin: 2,
                                yMax: 2,
                                borderColor: CONFIG.COLORS.yellow,
                                borderWidth: 1,
                                borderDash: [5, 5],
                                label: { content: 'Fed Target (2%)', display: true, position: 'start', color: CONFIG.COLORS.yellow, font: { size: 10 }, backgroundColor: 'transparent' },
                            },
                        },
                    },
                },
                scales: {
                    x: { ...CONFIG.CHART_DEFAULTS.scales.x },
                    y: {
                        ...CONFIG.CHART_DEFAULTS.scales.y,
                        title: { display: true, text: 'Inflation Rate (%)', color: CONFIG.COLORS.muted, font: { size: 11 } },
                    },
                },
            },
        });
    },

    renderVIX() {
        const data = DataStore.processed.vix;
        if (!data || data.length === 0) return;

        this.destroy('chart-vix');
        const ctx = document.getElementById('chart-vix').getContext('2d');

        const datasets = [{
            label: 'VIX',
            data: data.map(d => d.value),
            borderColor: CONFIG.COLORS.red,
            backgroundColor: CONFIG.tint('red', 0.05),
            fill: true,
            borderWidth: 1.5,
            pointRadius: 0,
            tension: 0.1,
        }];
        // Moving 5-year rolling bands (low vol = mean-1σ, high vol = mean+1σ)
        datasets.push(...this.buildBandDatasets(data, 'vix', CONFIG.STRATEGY.VIX_ROLLING_MONTHS, v => v.toFixed(1)));

        this.instances['chart-vix'] = new Chart(ctx, {
            type: 'line',
            data: {
                labels: data.map(d => d.date),
                datasets,
            },
            options: {
                ...this.getBaseOptions(),
                scales: {
                    x: { ...CONFIG.CHART_DEFAULTS.scales.x },
                    y: {
                        ...CONFIG.CHART_DEFAULTS.scales.y,
                        title: { display: true, text: 'VIX Level', color: CONFIG.COLORS.muted, font: { size: 11 } },
                    },
                },
            },
        });
    },

    renderYieldCurve() {
        const data = DataStore.processed.yieldCurve;
        if (!data || data.length === 0) return;

        this.destroy('chart-yieldcurve');
        const ctx = document.getElementById('chart-yieldcurve').getContext('2d');

        this.instances['chart-yieldcurve'] = new Chart(ctx, {
            type: 'line',
            data: {
                labels: data.map(d => d.date),
                datasets: [
                    {
                        label: '10Y-2Y Spread (%)',
                        data: data.map(d => d.value),
                        borderColor: CONFIG.COLORS.purple,
                        backgroundColor: data.map(d =>
                            d.value >= 0 ? CONFIG.tint('green', 0.08) : CONFIG.tint('red', 0.08)
                        ),
                        fill: true,
                        borderWidth: 1.5,
                        pointRadius: 0,
                        tension: 0.1,
                    },
                    {
                        label: '20-Day MA',
                        data: data.map(d => d.ma20),
                        borderColor: CONFIG.COLORS.yellow,
                        borderWidth: 1.5,
                        borderDash: [5, 5],
                        pointRadius: 0,
                        tension: 0.1,
                    },
                ],
            },
            options: {
                ...this.getBaseOptions(),
                plugins: {
                    ...CONFIG.CHART_DEFAULTS.plugins,
                    annotation: {
                        annotations: {
                            zero: {
                                type: 'line',
                                yMin: 0,
                                yMax: 0,
                                borderColor: CONFIG.COLORS.red,
                                borderWidth: 2,
                                label: { content: 'Inversion Line', display: true, position: 'start', color: CONFIG.COLORS.red, font: { size: 10 }, backgroundColor: 'transparent' },
                            },
                        },
                    },
                },
                scales: {
                    x: { ...CONFIG.CHART_DEFAULTS.scales.x },
                    y: {
                        ...CONFIG.CHART_DEFAULTS.scales.y,
                        title: { display: true, text: 'Spread (%)', color: CONFIG.COLORS.muted, font: { size: 11 } },
                    },
                },
            },
        });
    },
};
