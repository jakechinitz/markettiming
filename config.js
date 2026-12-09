// Configuration and series definitions
const CONFIG = {
    // FRED API — keys are injected at build time; CSV fallback needs no key
    FRED_BASE_URL: 'https://api.stlouisfed.org/fred/series/observations',
    FRED_API_KEYS: [
        '__FRED_API_KEY_1__',
        '__FRED_API_KEY_2__',
    ],

    // FRED series IDs
    SERIES: {
        SP500: 'SP500',
        UNRATE: 'UNRATE',
        CPIAUCSL: 'CPIAUCSL',
        // CPI nowcast inputs: core and food CPI, weekly retail gasoline
        CPI_CORE: 'CPILFESL',
        CPI_FOOD: 'CPIUFDSL',
        GASOLINE: 'GASREGW',
        VIXCLS: 'VIXCLS',
        // Household equity allocation — directly/indirectly held equities as % of financial assets
        EQUITY_ALLOC: 'BOGZ1FL153064486Q',
        // Initial Jobless Claims (weekly) — leading flow indicator for unemployment
        ICSA: 'ICSA',
        // Continued Claims / Insured Unemployment (weekly) — tracks the level
        CCSA: 'CCSA',
        // 10-Year minus 2-Year Treasury spread (yield curve)
        T10Y2Y: 'T10Y2Y',
        // Effective Federal Funds Rate — DAILY (DFF, from 1954). Daily so a
        // rate change registers the day after an FOMC decision; the monthly
        // FEDFUNDS average lagged a hike by ~1.5–2 months.
        FEDFUNDS: 'DFF',
    },

    // Publication lags in months (how long after the reference period
    // before the data is actually available to an investor)
    PUB_LAG: {
        SP500: 0,       // real-time
        VIX: 0,         // real-time
        UNEMPLOYMENT: 1, // released ~1 month after reference month
        CPI: 2,         // released ~2 months after reference month
        EQUITY_ALLOC: 1, // dated at quarter END; ~2.5-month Z.1 lag, but nowcast from the S&P (0.5pp error), so ~1 month
        CAPE: 2,        // derived from S&P + CPI, so limited by CPI lag
        YIELD_CURVE: 0, // real-time daily data
        PIE: 2,         // same lag structure as CAPE (valuation uses CPI/earnings)
        FED_FUNDS: 0,   // daily effective rate is observable next business day; FOMC decisions are public immediately
    },

    // Chart colors
    COLORS: {
        blue: '#4f8ff7',
        green: '#34d399',
        red: '#f87171',
        yellow: '#fbbf24',
        purple: '#a78bfa',
        orange: '#fb923c',
        cyan: '#22d3ee',
        gray: '#6b7084',
        white: '#e8e9ed',
        nowcast: '#ff79c6',
        gridLine: 'rgba(45, 48, 72, 0.5)',
        gridLineLight: 'rgba(45, 48, 72, 0.3)',
    },

    // Strategy thresholds — all z-score based (standard deviations from mean)
    STRATEGY: {
        // Unified z-score thresholds: above +1σ → bearish, below -1σ → bullish
        STDDEV_BEARISH: 1,         // z ≥ +1σ → bearish (-1)
        STDDEV_BULLISH: -1,        // z ≤ -1σ → bullish (+1)
        // VIX uses a rolling window (regime-adaptive); CAPE/PIE/allocation use full history
        VIX_ROLLING_MONTHS: 60,    // 5-year rolling window for VIX z-score
        VIX_CRISIS_STDDEV: 2,      // z ≥ +2σ → crisis cap (for VIX crisis cap toggle)
        UNEMPLOYMENT_MA_MONTHS: 12,
        SP500_MA_DAYS: 200,
        YIELD_CURVE_INVERSION: 0, // spread below 0 = inverted = bearish
    },

    // Default chart options
    CHART_DEFAULTS: {
        responsive: true,
        maintainAspectRatio: false,
        interaction: {
            mode: 'index',
            intersect: false,
        },
        plugins: {
            legend: {
                labels: {
                    color: '#9ca0b0',
                    font: { size: 11 },
                    usePointStyle: true,
                    pointStyleWidth: 10,
                },
            },
            tooltip: {
                backgroundColor: '#1e2130',
                titleColor: '#e8e9ed',
                bodyColor: '#9ca0b0',
                borderColor: '#2d3048',
                borderWidth: 1,
                padding: 10,
                cornerRadius: 6,
                titleFont: { size: 12, weight: '600' },
                bodyFont: { size: 11 },
            },
        },
        scales: {
            x: {
                type: 'time',
                grid: {
                    color: 'rgba(45, 48, 72, 0.3)',
                    drawBorder: false,
                },
                ticks: {
                    color: '#6b7084',
                    font: { size: 10 },
                    maxTicksLimit: 12,
                },
            },
            y: {
                grid: {
                    color: 'rgba(45, 48, 72, 0.3)',
                    drawBorder: false,
                },
                ticks: {
                    color: '#6b7084',
                    font: { size: 10 },
                },
            },
        },
    },
};
