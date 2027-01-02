// Data fetching, processing, and nowcasting module
// Sources: Yahoo Finance (S&P 500, VIX), FRED (economic data), Shiller/GitHub CSV (historical earnings/CAPE)
const DataStore = {
    raw: {},
    processed: {},
    status: {},

    // CORS proxies — tried in order when direct fetch fails.
    // These free public proxies come and go; the pre-fetched static files
    // (data/fred, data/yahoo) are the reliable same-origin path. Proxies are
    // only a fallback for local dev or when static files are unavailable.
    CORS_PROXIES: [
        url => `https://api.allorigins.win/raw?url=${encodeURIComponent(url)}`,
        url => `https://api.codetabs.com/v1/proxy?quest=${encodeURIComponent(url)}`,
        url => `https://thingproxy.freeboard.io/fetch/${url}`,
        url => `https://corsproxy.io/?url=${encodeURIComponent(url)}`,
    ],

    // Shiller data sources (XLS is primary/authoritative, CSV is fallback)
    SHILLER_XLS_URL: 'http://www.econ.yale.edu/~shiller/data/ie_data.xls',     // frozen since Oct 2023
    SHILLER_CSV_URL: 'https://raw.githubusercontent.com/datasets/s-and-p-500/main/data/data.csv',

    // ─── Low-level fetchers ──────────────────────────────────────────

    async _fetch(url, timeoutMs = 15000) {
        const controller = new AbortController();
        const timer = setTimeout(() => controller.abort(), timeoutMs);
        try {
            const resp = await fetch(url, { signal: controller.signal });
            return resp;
        } finally {
            clearTimeout(timer);
        }
    },

    // Try a URL directly, then through each CORS proxy
    async _fetchWithProxies(url, timeoutMs = 15000) {
        const errors = [];
        const urls = [url, ...this.CORS_PROXIES.map(make => make(url))];
        for (const u of urls) {
            try {
                const resp = await this._fetch(u, timeoutMs);
                if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
                return resp;
            } catch (err) {
                errors.push(err.message);
            }
        }
        throw new Error(errors.join(' | '));
    },

    _sleep(ms) {
        return new Promise(resolve => setTimeout(resolve, ms));
    },

    // Run async tasks with a concurrency cap so we don't overwhelm free CORS
    // proxies (they rate-limit and reject most requests when hit all at once).
    // Returns results aligned to the input order, Promise.allSettled style.
    async _runLimited(tasks, limit = 3) {
        const results = new Array(tasks.length);
        let next = 0;
        const worker = async () => {
            while (next < tasks.length) {
                const i = next++;
                try {
                    results[i] = { status: 'fulfilled', value: await tasks[i]() };
                } catch (err) {
                    results[i] = { status: 'rejected', reason: err };
                }
            }
        };
        const workers = [];
        for (let w = 0; w < Math.min(limit, tasks.length); w++) workers.push(worker());
        await Promise.all(workers);
        return results;
    },

    // ─── FRED fetcher (JSON API with key → CSV via proxy fallback) ──

    _getFredKeys() {
        const keys = (CONFIG.FRED_API_KEYS || []).filter(k => k && !k.startsWith('__'));
        try {
            const urlKey = new URLSearchParams(window.location.search).get('fred_key');
            if (urlKey && !keys.includes(urlKey)) keys.unshift(urlKey);
        } catch (e) { /* ignore */ }
        return keys;
    },

    _parseFredJson(json, seriesId) {
        if (json.error_message) throw new Error(`FRED: ${json.error_message}`);
        const obs = (json.observations || [])
            .filter(o => o.value !== '.')
            .map(o => ({ date: o.date, value: parseFloat(o.value) }));
        if (obs.length === 0) throw new Error(`No data for ${seriesId}`);
        return obs;
    },

    _parseFredCsv(csv, seriesId) {
        const lines = csv.trim().split(/\r?\n/);
        if (lines.length < 2) throw new Error(`No CSV data for ${seriesId}`);
        const out = [];
        for (let i = 1; i < lines.length; i++) {
            const parts = lines[i].split(',');
            const date = (parts[0] || '').trim();
            const valueRaw = (parts[1] || '').trim();
            if (!date || !valueRaw || valueRaw === '.') continue;
            // Skip if the first column isn't a date (guards against stray header/footer rows)
            if (!/^\d{4}-\d{2}-\d{2}/.test(date)) continue;
            const value = parseFloat(valueRaw);
            if (isNaN(value)) continue;
            out.push({ date, value });
        }
        if (out.length === 0) throw new Error(`No valid observations for ${seriesId}`);
        return out;
    },

    // Heuristic: does this text look like CSV data (vs. an HTML error page)?
    _looksLikeCsv(text) {
        const head = text.trimStart();
        if (head.startsWith('<')) return false; // HTML error page
        return head.includes(',') && /\d/.test(head.slice(0, 200));
    },

    async fetchFred(seriesId, startDate) {
        const errors = [];

        // Strategy 0: Pre-fetched static CSV (built by GitHub Actions, same-origin = no CORS)
        try {
            const resp = await this._fetch(`data/fred/${seriesId}.csv`, 4000);
            if (resp.ok) {
                const csv = await resp.text();
                // FRED's CSV header is "observation_date,..." (older exports used "DATE").
                // Accept anything that looks like CSV, not just a specific header.
                if (this._looksLikeCsv(csv)) {
                    const data = this._parseFredCsv(csv, seriesId);
                    console.log(`[FRED] ${seriesId} via pre-fetched static file (${data.length} pts)`);
                    if (startDate) return data.filter(d => d.date >= startDate);
                    return data;
                }
            }
        } catch (err) {
            errors.push(`static: ${err.message}`);
        }

        const keys = this._getFredKeys();

        // Strategy 1: FRED JSON API with API key (has CORS headers)
        for (const key of keys) {
            try {
                const params = new URLSearchParams({
                    series_id: seriesId, file_type: 'json', sort_order: 'asc', api_key: key,
                });
                if (startDate) params.set('observation_start', startDate);
                const url = `${CONFIG.FRED_BASE_URL}?${params}`;
                console.log(`[FRED] ${seriesId} via API (key ...${key.slice(-4)})`);
                const resp = await this._fetch(url);
                if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
                return this._parseFredJson(await resp.json(), seriesId);
            } catch (err) {
                errors.push(`api(${key.slice(-4)}): ${err.message}`);
            }
        }

        // Strategy 2: FRED JSON API via CORS proxy (with key)
        for (const key of keys) {
            const params = new URLSearchParams({
                series_id: seriesId, file_type: 'json', sort_order: 'asc', api_key: key,
            });
            if (startDate) params.set('observation_start', startDate);
            const apiUrl = `${CONFIG.FRED_BASE_URL}?${params}`;
            for (const makeProxy of this.CORS_PROXIES) {
                try {
                    const proxied = makeProxy(apiUrl);
                    console.log(`[FRED] ${seriesId} via API proxy`);
                    const resp = await this._fetch(proxied, 20000);
                    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
                    return this._parseFredJson(await resp.json(), seriesId);
                } catch (err) {
                    errors.push(`api-proxy: ${err.message}`);
                }
            }
        }

        // Strategy 3: FRED CSV endpoint via CORS proxy (no key needed).
        // Retry each proxy once with backoff — proxies are flaky under load.
        const csvParams = new URLSearchParams({ id: seriesId });
        if (startDate) csvParams.set('cosd', startDate);
        const csvUrl = `https://fred.stlouisfed.org/graph/fredgraph.csv?${csvParams}`;
        for (const makeProxy of this.CORS_PROXIES) {
            for (let attempt = 0; attempt < 2; attempt++) {
                try {
                    if (attempt > 0) await this._sleep(800 * attempt);
                    const proxied = makeProxy(csvUrl);
                    console.log(`[FRED] ${seriesId} via CSV proxy (attempt ${attempt + 1})`);
                    const resp = await this._fetch(proxied, 20000);
                    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
                    const text = await resp.text();
                    if (!this._looksLikeCsv(text)) throw new Error('not CSV (proxy error page?)');
                    return this._parseFredCsv(text, seriesId);
                } catch (err) {
                    errors.push(`csv-proxy: ${err.message}`);
                }
            }
        }

        throw new Error(`FRED failed for ${seriesId}: ${errors.join(' | ')}`);
    },

    // ─── Yahoo Finance fetcher (v8 chart — no crumb needed) ─────────

    _parseYahooJson(json, symbol) {
        const result = json?.chart?.result?.[0];
        if (!result || !result.timestamp) throw new Error('No chart data');

        const timestamps = result.timestamp;
        const closes = result.indicators?.quote?.[0]?.close || [];
        const adjCloses = result.indicators?.adjclose?.[0]?.adjclose || closes;

        const data = [];
        for (let i = 0; i < timestamps.length; i++) {
            const val = adjCloses[i] ?? closes[i];
            if (val == null || isNaN(val)) continue;
            const d = new Date(timestamps[i] * 1000);
            data.push({ date: d.toISOString().substring(0, 10), value: val });
        }
        if (data.length === 0) throw new Error('No valid data points');
        console.log(`[Yahoo] ${symbol}: ${data.length} daily points (${data[0].date} → ${data[data.length-1].date})`);
        return data;
    },

    async fetchYahoo(symbol) {
        const errors = [];

        // Strategy 0: Pre-fetched static JSON (built by GitHub Actions, same-origin)
        const filename = symbol.replace('^', '');
        try {
            const resp = await this._fetch(`data/yahoo/${filename}.json`, 3000);
            if (resp.ok) {
                const text = await resp.text();
                if (text.startsWith('{')) {
                    const json = JSON.parse(text);
                    return this._parseYahooJson(json, symbol);
                }
            }
        } catch (err) {
            errors.push(`static: ${err.message}`);
        }

        // Strategy 1: Live Yahoo v8 API (direct + proxied)
        const sym = encodeURIComponent(symbol);
        const period1 = Math.floor((Date.now() - 35 * 365.25 * 86400000) / 1000);
        const period2 = Math.floor(Date.now() / 1000);
        const qs = `?period1=${period1}&period2=${period2}&interval=1d&includeAdjustedClose=true`;
        const baseUrls = [
            `https://query1.finance.yahoo.com/v8/finance/chart/${sym}${qs}`,
            `https://query2.finance.yahoo.com/v8/finance/chart/${sym}${qs}`,
        ];
        let json;
        for (const baseUrl of baseUrls) {
            const urls = [baseUrl, ...this.CORS_PROXIES.map(make => make(baseUrl))];
            for (const url of urls) {
                try {
                    console.log(`[Yahoo] ${symbol} via ${url.substring(0, 55)}...`);
                    const resp = await this._fetch(url, 30000);
                    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
                    json = await resp.json();
                    break;
                } catch (err) {
                    errors.push(err.message);
                }
            }
            if (json) break;
        }
        if (!json) throw new Error(`Yahoo failed for ${symbol}: ${errors.join(' | ')}`);

        return this._parseYahooJson(json, symbol);
    },

    // Series only the leveraged backtest needs: S&P 500 with dividends, 10-year Treasury yield,
    // 13-week T-bill yield. Loaded the first time that backtest is switched on.
    backtestExtras: null,
    async loadBacktestExtras() {
        if (this.backtestExtras) return this.backtestExtras;
        const [sp500tr, tnx, irx] = await Promise.all(['^SP500TR', '^TNX', '^IRX'].map(s => this.fetchYahoo(s)));
        this.backtestExtras = { sp500tr, tnx, irx };
        return this.backtestExtras;
    },

    // ─── Shiller data fetcher (XLS primary, CSV fallback) ───────────
    // Returns [{date, sp500, dividend, earnings, cape, cpi}, ...]

    // Shiller monthly S&P data (price, dividends, earnings, CPI, CAPE).
    //
    // Sources, freshest wins (Shiller stopped updating the Yale spreadsheet in
    // 2023 -- its earnings end June 2023 -- and now publishes via shillerdata.com,
    // which the datasets/s-and-p-500 GitHub mirror tracks monthly):
    //   1. data/shiller/shiller.csv  same-origin copy pre-fetched by GitHub Actions
    //   2. GitHub mirror CSV         direct (raw.githubusercontent.com allows CORS)
    //   3. Yale XLS                  frozen; only if neither CSV has newer earnings
    // The two agree to <0.1% on earnings where they overlap (checked 2026-12).
    async fetchShillerData() {
        const lastEarnings = rows => {
            for (let i = rows.length - 1; i >= 0; i--) if (rows[i].earnings > 0) return rows[i].date.substring(0, 7);
            return '';
        };
        const sources = [
            ['pre-fetched mirror', async () => this._parseShillerCSV(await (await this._fetch('data/shiller/shiller.csv', 8000)).text())],
            ['GitHub mirror', async () => this._parseShillerCSV(await (await this._fetchWithProxies(this.SHILLER_CSV_URL, 20000)).text())],
            ['Yale XLS (frozen 2023)', async () => {
                if (typeof XLSX === 'undefined') throw new Error('XLSX library not loaded');
                return this._fetchShillerXLS();
            }],
        ];
        let best = null;
        const errors = [];
        for (const [name, load] of sources) {
            // stop once we have data with earnings from the last ~9 months
            if (best && best.through >= new Date(Date.now() - 270 * 86400000).toISOString().substring(0, 7)) break;
            if (best && name.startsWith('Yale') && best.through > '2023-06') break;
            try {
                const rows = await load();
                if (rows.length < 1000) throw new Error(`only ${rows.length} rows`);
                const through = lastEarnings(rows);
                console.log(`[Shiller] ${name}: ${rows.length} months, earnings through ${through}`);
                if (!best || through > best.through) best = { name, rows, through };
            } catch (err) {
                errors.push(`${name}: ${err.message}`);
            }
        }
        if (!best) throw new Error(errors.join(' | '));
        this.shillerSource = `${best.name}, earnings through ${best.through}`;
        return best.rows;
    },

    // Fetch and parse Shiller's original XLS from Yale
    async _fetchShillerXLS() {
        console.log('[Shiller] Fetching Yale XLS...');
        const resp = await this._fetchWithProxies(this.SHILLER_XLS_URL, 30000);
        const buf = await resp.arrayBuffer();
        const workbook = XLSX.read(new Uint8Array(buf), { type: 'array' });
        const sheet = workbook.Sheets['Data'];
        if (!sheet) throw new Error('No "Data" sheet found');
        return this._parseShillerSheet(sheet);
    },

    // Parse the "Data" sheet from Shiller's XLS
    // Date is decimal (1871.01 = Jan 1871), header at row 8, data starts row 9
    _parseShillerSheet(sheet) {
        const rows = XLSX.utils.sheet_to_json(sheet, { header: 1, defval: null });
        const data = [];

        // Find header row — look for a row containing "Date" and "Price" or "S&P" or "P"
        let headerIdx = -1;
        for (let i = 0; i < Math.min(rows.length, 15); i++) {
            const row = rows[i];
            if (!row) continue;
            const first = String(row[0] || '').toLowerCase();
            if (first === 'date' || first.includes('date')) {
                headerIdx = i;
                break;
            }
        }
        if (headerIdx < 0) headerIdx = 7; // Default per Shiller's standard format

        // Map column headers to indices
        const header = (rows[headerIdx] || []).map(h => String(h || '').trim().toLowerCase());
        const colMap = {};
        for (let c = 0; c < header.length; c++) {
            const h = header[c];
            if (h === 'date' && colMap.date === undefined) colMap.date = c;
            else if ((h === 'p' || h === 's&p comp.' || h.includes('s&p')) && colMap.sp500 === undefined) colMap.sp500 = c;
            else if ((h === 'd' || h === 'dividend') && colMap.dividend === undefined) colMap.dividend = c;
            else if ((h === 'e' || h === 'earnings') && colMap.earnings === undefined) colMap.earnings = c;
            else if (h === 'cpi' && colMap.cpi === undefined) colMap.cpi = c;
            else if ((h === 'cape' || h === 'pe10') && colMap.cape === undefined) colMap.cape = c;
        }

        // Fallback to positional if header detection failed
        if (colMap.date === undefined) colMap.date = 0;
        if (colMap.sp500 === undefined) colMap.sp500 = 1;
        if (colMap.dividend === undefined) colMap.dividend = 2;
        if (colMap.earnings === undefined) colMap.earnings = 3;
        if (colMap.cpi === undefined) colMap.cpi = 4;
        if (colMap.cape === undefined) colMap.cape = 12; // Column M in standard Shiller format

        for (let i = headerIdx + 1; i < rows.length; i++) {
            const row = rows[i];
            if (!row || row.length < 5) continue;

            // Parse decimal date (e.g., 2024.01 = Jan 2024, 2024.1 = Oct 2024)
            const rawDate = row[colMap.date];
            if (rawDate == null || rawDate === '') continue;
            const dateNum = parseFloat(rawDate);
            if (isNaN(dateNum) || dateNum < 1800 || dateNum > 2100) continue;

            const year = Math.floor(dateNum);
            const monthFrac = Math.round((dateNum - year) * 100);
            const month = monthFrac >= 1 && monthFrac <= 12 ? monthFrac : 1;
            const date = `${year}-${String(month).padStart(2, '0')}-01`;

            const sp500 = parseFloat(row[colMap.sp500]);
            const dividend = parseFloat(row[colMap.dividend]);
            const earnings = parseFloat(row[colMap.earnings]);
            const cpi = parseFloat(row[colMap.cpi]);
            const cape = parseFloat(row[colMap.cape]);

            if (isNaN(sp500) && isNaN(earnings)) continue;

            data.push({
                date,
                sp500: isNaN(sp500) ? null : sp500,
                dividend: (isNaN(dividend) || dividend <= 0) ? null : dividend,
                earnings: (isNaN(earnings) || earnings <= 0) ? null : earnings,
                cape: (isNaN(cape) || cape <= 0) ? null : cape,
                cpi: (isNaN(cpi) || cpi <= 0) ? null : cpi,
            });
        }
        return data;
    },

    // Parse GitHub CSV (datasets/s-and-p-500 format) — fallback
    // Columns: Date,SP500,Dividend,Earnings,Consumer Price Index,Long Interest Rate,Real Price,Real Dividend,Real Earnings,PE10
    _parseShillerCSV(csv) {
        const lines = csv.trim().split('\n');
        const data = [];
        for (let i = 1; i < lines.length; i++) {
            const cols = lines[i].split(',');
            if (cols.length < 10) continue;
            const dateStr = cols[0];
            const sp500 = parseFloat(cols[1]);
            const dividend = parseFloat(cols[2]);
            const earnings = parseFloat(cols[3]);
            const cpi = parseFloat(cols[4]);
            const pe10 = parseFloat(cols[9]);
            if (!dateStr || (isNaN(sp500) && isNaN(earnings))) continue;
            const date = dateStr.length <= 7 ? dateStr + '-01' : dateStr.substring(0, 10);
            data.push({
                date,
                sp500: isNaN(sp500) ? null : sp500,
                dividend: (isNaN(dividend) || dividend <= 0) ? null : dividend,
                earnings: (isNaN(earnings) || earnings <= 0) ? null : earnings,
                cape: (isNaN(pe10) || pe10 <= 0) ? null : pe10,
                cpi: (isNaN(cpi) || cpi <= 0) ? null : cpi,
            });
        }
        return data;
    },

    // ─── Main loader ─────────────────────────────────────────────────

    async loadAllSeries() {
        this.status = {};

        // Fetch everything — Yahoo for market data, FRED for economic data, Shiller for historical
        const series = {
            sp500: {
                label: 'S&P 500',
                fn: () => this.fetchYahoo('^GSPC'),
            },
            vix: {
                label: 'VIX',
                fn: () => this.fetchYahoo('^VIX'),
            },
            unemployment: {
                label: 'Unemployment',
                fn: () => this.fetchFred(CONFIG.SERIES.UNRATE),
            },
            cpi: {
                label: 'CPI',
                fn: () => this.fetchFred(CONFIG.SERIES.CPIAUCSL),
            },
            cpiCore: {
                label: 'Core CPI',
                fn: () => this.fetchFred(CONFIG.SERIES.CPI_CORE),
            },
            cpiFood: {
                label: 'Food CPI',
                fn: () => this.fetchFred(CONFIG.SERIES.CPI_FOOD),
            },
            gasoline: {
                label: 'Retail Gasoline',
                fn: () => this.fetchFred(CONFIG.SERIES.GASOLINE),
            },
            equityAlloc: {
                label: 'Equity Allocation',
                fn: () => this.fetchFred(CONFIG.SERIES.EQUITY_ALLOC),
            },
            icsa: {
                label: 'Initial Claims',
                fn: () => this.fetchFred(CONFIG.SERIES.ICSA),
            },
            ccsa: {
                label: 'Continued Claims',
                fn: () => this.fetchFred(CONFIG.SERIES.CCSA),
            },
            yieldCurve: {
                label: 'Yield Curve',
                fn: () => this.fetchFred(CONFIG.SERIES.T10Y2Y, '1990-01-01'),
            },
            fedFunds: {
                label: 'Fed Funds Rate',
                fn: () => this.fetchFred(CONFIG.SERIES.FEDFUNDS),
            },
            shiller: {
                label: 'Shiller Earnings/CAPE',
                fn: () => this.fetchShillerData(),
            },
        };

        // Limit concurrency: free CORS proxies reject most requests when many
        // fire at once. Throttling to a few at a time dramatically improves the
        // success rate of the proxy fallback path.
        const keys = Object.keys(series);
        const results = await this._runLimited(keys.map(k => series[k].fn), 3);

        let loadedCount = 0;
        let failedCount = 0;

        // Map source names from the fetch functions
        const sourceNames = {
            sp500: 'Yahoo Finance',
            vix: 'Yahoo Finance',
            unemployment: 'FRED',
            cpi: 'FRED',
            cpiCore: 'FRED',
            cpiFood: 'FRED',
            gasoline: 'FRED',
            equityAlloc: 'FRED',
            icsa: 'FRED',
            ccsa: 'FRED',
            yieldCurve: 'FRED',
            fedFunds: 'FRED',
            shiller: 'Shiller',
        };

        keys.forEach((key, i) => {
            if (results[i].status === 'fulfilled') {
                this.raw[key] = results[i].value;
                this.status[key] = {
                    ok: true,
                    label: series[key].label,
                    source: key === 'shiller' && this.shillerSource ? this.shillerSource : sourceNames[key],
                    count: results[i].value.length,
                };
                loadedCount++;
            } else {
                const errMsg = results[i].reason?.message || 'Unknown error';
                console.error(`Failed to load ${key}:`, errMsg);
                this.raw[key] = [];
                this.status[key] = { ok: false, label: series[key].label, error: errMsg };
                failedCount++;
            }
        });

        if (loadedCount === 0) {
            throw new Error('All data series failed to load. Check your network connection.');
        }

        this.processData();
        return { loadedCount, failedCount, total: keys.length };
    },

    // ─── Data processing ─────────────────────────────────────────────

    processData() {
        const steps = [
            ['sp500', () => this.processSP500()],
            ['unemployment', () => this.processUnemployment()],
            ['cpi', () => this.processCPI()],
            ['vix', () => this.processVIX()],
            ['equityAlloc', () => this.processEquityAllocation()],
            ['yieldCurve', () => this.processYieldCurve()],
            ['fedFunds', () => this.processFedFunds()],
            ['cape', () => this.computeCAPE()],
            ['trailingPE', () => this.computeTrailingPE()],
            ['pie', () => this.computePIE()],
        ];

        for (const [key, fn] of steps) {
            try {
                fn();
            } catch (err) {
                console.error(`[processData] ${key} failed:`, err);
                if (!this.processed[key]) this.processed[key] = [];
                this.status[key] = {
                    ...(this.status[key] || { label: key }),
                    ok: false,
                    error: `Processing failed: ${err.message}`,
                };
            }
        }
    },

    // ─── Small numeric helpers used by the nowcasts ───────────────────

    _monthKey(d) { return d.substring(0, 7); },

    _shiftMonth(key, n) {
        const [y, m] = key.split('-').map(Number);
        const t = y * 12 + (m - 1) + n;
        return `${Math.floor(t / 12)}-${String((t % 12) + 1).padStart(2, '0')}`;
    },

    // Monthly series -> one row per calendar month, filling any missing month
    // (e.g. the October 2025 CPI that was never published) log-linearly.
    // Filled rows carry interpolated: true.
    _fillMonthly(data) {
        if (!data || data.length === 0) return [];
        const byKey = {};
        data.forEach(d => { if (d.value > 0) byKey[this._monthKey(d.date)] = d.value; });
        const keys = Object.keys(byKey).sort();
        const out = [];
        for (let k = keys[0]; k <= keys[keys.length - 1]; k = this._shiftMonth(k, 1)) {
            if (byKey[k] !== undefined) { out.push({ date: k + '-01', value: byKey[k], interpolated: false }); continue; }
            let a = k, b = k;
            while (byKey[a] === undefined) a = this._shiftMonth(a, -1);
            while (byKey[b] === undefined) b = this._shiftMonth(b, 1);
            const span = (Number(b.slice(0, 4)) * 12 + Number(b.slice(5))) - (Number(a.slice(0, 4)) * 12 + Number(a.slice(5)));
            const pos = (Number(k.slice(0, 4)) * 12 + Number(k.slice(5))) - (Number(a.slice(0, 4)) * 12 + Number(a.slice(5)));
            const v = Math.exp(Math.log(byKey[a]) + (Math.log(byKey[b]) - Math.log(byKey[a])) * pos / span);
            out.push({ date: k + '-01', value: v, interpolated: true });
        }
        return out;
    },

    // Ordinary least squares via the normal equations (tiny ridge for stability).
    _ols(X, y) {
        const p = X[0].length;
        const A = Array.from({ length: p }, () => new Array(p + 1).fill(0));
        for (let r = 0; r < X.length; r++) {
            for (let i = 0; i < p; i++) {
                A[i][p] += X[r][i] * y[r];
                for (let j = 0; j < p; j++) A[i][j] += X[r][i] * X[r][j];
            }
        }
        for (let i = 0; i < p; i++) A[i][i] += 1e-9;
        for (let c = 0; c < p; c++) {                      // Gauss-Jordan with partial pivoting
            let piv = c;
            for (let r = c + 1; r < p; r++) if (Math.abs(A[r][c]) > Math.abs(A[piv][c])) piv = r;
            [A[c], A[piv]] = [A[piv], A[c]];
            for (let r = 0; r < p; r++) {
                if (r === c || A[c][c] === 0) continue;
                const f = A[r][c] / A[c][c];
                for (let k = c; k <= p; k++) A[r][k] -= f * A[c][k];
            }
        }
        return A.map((row, i) => row[p] / row[i]);
    },

    _dot(a, b) { return a.reduce((s, v, i) => s + v * b[i], 0); },

    // Average of weekly observations per calendar month; `complete` once data
    // exists past the month's end.
    _weeklyByMonth(data) {
        const sums = {};
        data.forEach(d => {
            const k = this._monthKey(d.date);
            (sums[k] = sums[k] || { s: 0, n: 0, sHalf: 0, nHalf: 0 });
            sums[k].s += d.value; sums[k].n++;
            if (Number(d.date.slice(8, 10)) <= 15) { sums[k].sHalf += d.value; sums[k].nHalf++; }
        });
        const lastKey = data.length ? this._monthKey(data[data.length - 1].date) : null;
        const out = {};
        Object.entries(sums).forEach(([k, v]) => {
            out[k] = { avg: v.s / v.n, half: v.nHalf ? v.sHalf / v.nHalf : null, n: v.n, complete: lastKey !== null && lastKey > k };
        });
        return out;
    },

    processSP500() {
        const data = this.raw.sp500 || [];
        if (data.length === 0) return;

        const maWindow = CONFIG.STRATEGY.SP500_MA_DAYS;
        const withMA = data.map((d, i) => {
            let ma = null;
            if (i >= maWindow - 1) {
                const slice = data.slice(i - maWindow + 1, i + 1);
                ma = slice.reduce((s, v) => s + v.value, 0) / maWindow;
            }
            return { date: d.date, value: d.value, ma200: ma };
        });

        this.processed.sp500 = withMA;
    },

    // Unemployment rate with a claims-based nowcast for the month after the
    // last release. Change in the rate is regressed on the month-over-month
    // log change in average initial (ICSA) and continued (CCSA) claims, fitted
    // on all history. Evaluated 2000-2026 (backtest/nowcast_eval.py): it stays
    // close to "no change" in normal months (where claims carry little signal
    // and the old hand-tuned rule was worse than no change) but reacts to real
    // shocks such as 2020. Missing months (Oct 2025) are filled log-linearly.
    processUnemployment() {
        const filled = this._fillMonthly(this.raw.unemployment || []);
        if (filled.length === 0) return;

        const maPeriod = CONFIG.STRATEGY.UNEMPLOYMENT_MA_MONTHS;
        const withMA = filled.map((d, i) => {
            let ma = null;
            if (i >= maPeriod - 1) {
                const slice = filled.slice(i - maPeriod + 1, i + 1);
                ma = slice.reduce((s, v) => s + v.value, 0) / maPeriod;
            }
            return { date: d.date, value: parseFloat(d.value.toFixed(2)), ma12: ma, nowcast: false, interpolated: d.interpolated };
        });

        try {
            const ic = this._weeklyByMonth((this.raw.icsa || []).filter(d => d.value > 0));
            const cc = this._weeklyByMonth((this.raw.ccsa || []).filter(d => d.value > 0));
            const byKey = {};
            filled.forEach(d => { byKey[this._monthKey(d.date)] = d; });
            const feats = key => {
                const p = this._shiftMonth(key, -1);
                if (!ic[key] || !ic[p] || !cc[key] || !cc[p]) return null;
                return [1, Math.log(ic[key].avg / ic[p].avg), Math.log(cc[key].avg / cc[p].avg)];
            };
            const X = [], y = [];
            Object.keys(byKey).sort().forEach(k => {
                const p = this._shiftMonth(k, -1);
                if (!byKey[p] || byKey[k].interpolated || byKey[p].interpolated) return;
                const x = feats(k);
                if (x && ic[k].complete && cc[k].complete) { X.push(x); y.push(byKey[k].value - byKey[p].value); }
            });
            const last = filled[filled.length - 1];
            const next = this._shiftMonth(this._monthKey(last.date), 1);
            const x = feats(next);
            if (X.length >= 120 && x && ic[next].n >= 2) {
                const b = this._ols(X, y);
                const delta = Math.max(-3, Math.min(3, this._dot(b, x)));
                const nowcastValue = Math.max(0, last.value + delta);
                const recent = withMA.slice(-(maPeriod - 1)).map(d => d.value);
                recent.push(nowcastValue);
                withMA.push({
                    date: next + '-01',
                    value: parseFloat(nowcastValue.toFixed(2)),
                    ma12: parseFloat((recent.reduce((s, v) => s + v, 0) / recent.length).toFixed(2)),
                    nowcast: true,
                });
                console.log(`[Unemployment] nowcast ${next}: ${nowcastValue.toFixed(2)}% (change ${delta >= 0 ? '+' : ''}${delta.toFixed(2)}pp)`);
            }
        } catch (err) {
            console.warn('[Unemployment] nowcast skipped:', err.message);
        }

        this.processed.unemployment = withMA;
    },

    // CPI with a gasoline-based nowcast.
    //
    // Model (evaluated out of sample 2000-2026 in backtest/nowcast_eval.py):
    //   headline MoM = a + b*core trend (6m) + c*food trend (12m) + d*gasoline change + month effects
    // fitted on all history at load time. Retail gasoline (weekly) is known in
    // real time, and energy drives most month-to-month CPI surprises:
    //   month just ended:   error 0.15pp vs 0.33pp for the old 3-month-trend rule
    //   month in progress:  error 0.26pp vs 0.62pp (2-month cumulative)
    // Year-over-year inflation is computed by DATE (not by row), with missing
    // months filled log-linearly.
    processCPI() {
        const filled = this._fillMonthly(this.raw.cpi || []);
        if (filled.length === 0) return;
        const rows = filled.map(d => ({ date: d.date, value: d.value, inflationRate: null, nowcast: false, interpolated: d.interpolated }));
        try {
            this._nowcastCPI(filled).forEach(r => rows.push(r));
        } catch (err) {
            console.warn('[CPI] nowcast skipped:', err.message);
        }
        const byKey = {};
        rows.forEach(r => { byKey[this._monthKey(r.date)] = r.value; });
        rows.forEach(r => {
            const base = byKey[this._shiftMonth(this._monthKey(r.date), -12)];
            if (base > 0) r.inflationRate = parseFloat((((r.value - base) / base) * 100).toFixed(2));
            if (r.nowcast) r.value = parseFloat(r.value.toFixed(3));
        });
        this.processed.cpi = rows;
    },

    _nowcastCPI(filled) {
        const core = this._fillMonthly(this.raw.cpiCore || []);
        const food = this._fillMonthly(this.raw.cpiFood || []);
        const gasW = (this.raw.gasoline || []).filter(d => d.value > 0);
        const headMoM = {}, coreMoM = {}, foodMoM = {};
        const toMoM = (arr, out) => { for (let i = 1; i < arr.length; i++) out[this._monthKey(arr[i].date)] = 100 * (arr[i].value / arr[i - 1].value - 1); };
        toMoM(filled, headMoM); toMoM(core, coreMoM); toMoM(food, foodMoM);
        const interp = new Set(filled.filter(d => d.interpolated).map(d => this._monthKey(d.date)));
        const gas = this._weeklyByMonth(gasW);

        const meanBack = (obj, key, from, n) => {       // mean of obj over months key-from-n+1 .. key-from
            let s = 0;
            for (let i = 0; i < n; i++) { const v = obj[this._shiftMonth(key, -from - i)]; if (v === undefined) return null; s += v; }
            return s / n;
        };
        const dummies = key => { const m = Number(key.slice(5)); return Array.from({ length: 11 }, (_, i) => (m === i + 2 ? 1 : 0)); };
        // full: CPI through t-1, whole month of gasoline; partial: CPI through t-2, first half of the month
        const feats = (key, lag, partial) => {
            const c = meanBack(coreMoM, key, lag, 6), f = meanBack(foodMoM, key, lag, 12);
            const g = gas[key], gp = gas[this._shiftMonth(key, -1)];
            const gNow = g ? (partial ? (g.half ?? g.avg) : g.avg) : null;
            if (c === null || f === null || !gNow || !gp) return null;
            return [1, c, f, 100 * (gNow / gp.avg - 1), ...dummies(key)];
        };
        const fit = (lag, partial) => {
            const X = [], y = [];
            Object.keys(headMoM).sort().forEach(k => {
                if (interp.has(k) || interp.has(this._shiftMonth(k, -1))) return;
                const x = feats(k, lag, partial);
                if (x) { X.push(x); y.push(headMoM[k]); }
            });
            if (X.length < 120) throw new Error('not enough history to fit');
            return this._ols(X, y);
        };
        const bFull = fit(1, false), bPart = fit(2, true);

        const lastKey = this._monthKey(filled[filled.length - 1].date);
        const nowKey = new Date().toISOString().substring(0, 7);
        const out = [];
        let level = filled[filled.length - 1].value;
        for (let k = this._shiftMonth(lastKey, 1), h = 1; k <= nowKey && h <= 3; k = this._shiftMonth(k, 1), h++) {
            const g = gas[k];
            if (!g) break;                                  // no gasoline data for this month yet
            const lag = h;                                  // trend uses CPI through the last published month
            const x = g.complete ? feats(k, lag, false) : feats(k, lag, true);
            if (!x) break;
            const mom = this._dot(g.complete ? bFull : bPart, x);
            level *= 1 + mom / 100;
            out.push({ date: k + '-01', value: level, inflationRate: null, nowcast: true, momNowcast: parseFloat(mom.toFixed(3)) });
        }
        if (out.length) console.log(`[CPI] nowcast ${out.map(r => `${r.date.slice(0, 7)} ${r.momNowcast >= 0 ? '+' : ''}${r.momNowcast}%`).join(', ')}`);
        return out;
    },

    processVIX() {
        const data = this.raw.vix || [];
        if (data.length === 0) return;
        this.processed.vix = data.map(d => ({ ...d, nowcast: false }));
    },

    // Household equity allocation (Fed Z.1, quarterly). FRED dates each
    // observation at the START of its quarter, but the value is the
    // quarter-END level, so each point is re-dated to the quarter's last month
    // (this also removes look-ahead in the lag-aware backtest). The nowcast
    // grows the equity share with the S&P 500 since that quarter end:
    // evaluated 1990-2026, error 0.49pp vs 1.86pp for the old start-of-quarter
    // base (which was worse than no nowcast at all).
    processEquityAllocation() {
        const data = this.raw.equityAlloc || [];
        if (data.length === 0) return;

        const processed = data.map(d => ({
            ...d,
            date: this._shiftMonth(this._monthKey(d.date), 2) + '-01',
            quarterStart: d.date,
            nowcast: false,
        }));

        const sp = this.raw.sp500 || [];
        if (sp.length > 0) {
            const spMonthEnd = {};
            this.getMonthlyValues(sp).forEach(d => { spMonthEnd[this._monthKey(d.date)] = d.value; });
            const last = processed[processed.length - 1];
            const baseKey = this._monthKey(last.date);
            const spBase = spMonthEnd[baseKey];
            const latestKey = this._monthKey(sp[sp.length - 1].date);
            if (spBase > 0) {
                const A = last.value / 100;
                for (let k = this._shiftMonth(baseKey, 1); k <= latestKey; k = this._shiftMonth(k, 1)) {
                    const spK = spMonthEnd[k];
                    if (!spK) continue;
                    const eq = A * (spK / spBase);
                    processed.push({ date: k + '-01', value: parseFloat((100 * eq / (eq + (1 - A))).toFixed(2)), nowcast: true });
                }
            }
        }

        this.processed.equityAlloc = processed;
    },

    processYieldCurve() {
        const data = this.raw.yieldCurve || [];
        if (data.length === 0) return;

        const maWindow = 20;
        const withMA = data.map((d, i) => {
            let ma = null;
            if (i >= maWindow - 1) {
                const slice = data.slice(i - maWindow + 1, i + 1);
                ma = slice.reduce((s, v) => s + v.value, 0) / maWindow;
            }
            return { date: d.date, value: d.value, ma20: ma, nowcast: false };
        });

        this.processed.yieldCurve = withMA;
    },

    // Daily effective federal funds rate (DFF). Kept at daily granularity so a
    // policy change shows up immediately; the data table reduces it to monthly.
    processFedFunds() {
        const data = this.raw.fedFunds || [];
        if (data.length === 0) return;
        this.processed.fedFunds = data.map(d => ({ date: d.date, value: d.value, nowcast: false }));
    },

    computeCAPE() {
        const shiller = this.raw.shiller || [];
        const earningsModel = this.buildMonthlyEarningsLookup();
        const monthlySP = this.getBlendedMonthlySP();
        if (monthlySP.length === 0) {
            this.processed.cape = [];
            return;
        }
        const cpiByMonth = {};
        shiller.forEach(d => {
            if (d.cpi && d.cpi > 0) cpiByMonth[d.date.substring(0, 7)] = d.cpi;
        });
        (this.raw.cpi || []).forEach(d => {
            if (d.value && d.value > 0) cpiByMonth[d.date.substring(0, 7)] = d.value;
        });

        const shillerCapeByMonth = {};
        shiller.forEach(d => {
            if (d.cape && d.cape > 0) shillerCapeByMonth[d.date.substring(0, 7)] = d.cape;
        });

        // Nowcast cutoff: based on last month with actual Shiller earnings data,
        // not Shiller's pre-computed CAPE. If we have real earnings, we can compute
        // a real CAPE — no need to mark it as nowcast.
        const confirmedEarningsMonths = shiller
            .filter(d => d.earnings && d.earnings > 0)
            .map(d => d.date.substring(0, 7))
            .sort();
        const lastConfirmedMonth = confirmedEarningsMonths.length > 0
            ? confirmedEarningsMonths[confirmedEarningsMonths.length - 1] : null;
        const latestKnownCPI = Object.values(cpiByMonth).filter(v => v > 0).slice(-1)[0] || null;
        const cape = [];

        for (let i = 0; i < monthlySP.length; i++) {
            if (i < 119) continue;

            const monthKey = monthlySP[i].date.substring(0, 7);
            const price = monthlySP[i].value;
            const cpiNow = cpiByMonth[monthKey] || latestKnownCPI;
            if (!price || price <= 0 || !cpiNow || cpiNow <= 0) continue;

            const realEarningsWindow = [];
            for (let j = i - 119; j <= i; j++) {
                const wMonth = monthlySP[j].date.substring(0, 7);
                const eNominal = earningsModel.lookup[wMonth];
                const cpiThen = cpiByMonth[wMonth] || latestKnownCPI;
                if (!eNominal || eNominal <= 0 || !cpiThen || cpiThen <= 0) continue;
                realEarningsWindow.push(eNominal * (cpiNow / cpiThen));
            }

            if (realEarningsWindow.length < 100) continue;

            const avgRealE = realEarningsWindow.reduce((s, v) => s + v, 0) / realEarningsWindow.length;
            if (avgRealE <= 0) continue;

            const computed = price / avgRealE;
            const shillerCape = shillerCapeByMonth[monthKey];
            const isNowcast = !lastConfirmedMonth || monthKey > lastConfirmedMonth;

            cape.push({
                date: monthlySP[i].date,
                value: parseFloat((shillerCape || computed).toFixed(2)),
                nowcast: isNowcast,
            });
        }

        this.processed.cape = cape;
    },

    computeTrailingPE() {
        const shiller = this.raw.shiller || [];

        if (shiller.length > 0) {
            const pe = [];
            // Use last entry with actual earnings (not a row with zeros from stale CSV)
            const lastEntry = [...shiller].reverse().find(d => d.earnings > 0) || shiller[shiller.length - 1];

            for (const d of shiller) {
                if (d.earnings > 0 && d.sp500 > 0) {
                    pe.push({
                        date: d.date.substring(0, 10),
                        value: parseFloat((d.sp500 / d.earnings).toFixed(2)),
                        nowcast: false,
                    });
                }
            }

            // Nowcast: extend to present using last known earnings + growth rate
            if (lastEntry && lastEntry.earnings > 0) {
                const lastShillerMonth = lastEntry.date.substring(0, 7);
                const monthlySP = this.getBlendedMonthlySP();

                let earningsGrowthRate = 0;
                if (shiller.length >= 13) {
                    const e12ago = shiller[shiller.length - 13].earnings;
                    if (e12ago > 0) {
                        earningsGrowthRate = (lastEntry.earnings / e12ago) - 1;
                    }
                }

                for (const sp of monthlySP) {
                    const spMonth = sp.date.substring(0, 7);
                    if (spMonth > lastShillerMonth) {
                        const monthsDiff = (new Date(sp.date) - new Date(lastEntry.date)) / (30.44 * 86400000);
                        const projEarnings = lastEntry.earnings * Math.pow(1 + earningsGrowthRate, monthsDiff / 12);
                        if (projEarnings > 0) {
                            pe.push({
                                date: sp.date,
                                value: parseFloat((sp.value / projEarnings).toFixed(2)),
                                nowcast: true,
                            });
                        }
                    }
                }
            }

            pe.sort((a, b) => a.date.localeCompare(b.date));
            this.processed.trailingPE = pe;
            return;
        }

        this.processed.trailingPE = [];
    },

    // P/IE (Price to Integrated Equity) — OSAM "Earnings Mirage" methodology
    computePIE() {
        const shiller = this.raw.shiller || [];
        if (shiller.length === 0) {
            this.processed.pie = [];
            return;
        }

        const cpiByMonth = {};
        shiller.forEach(d => {
            if (d.cpi && d.cpi > 0) cpiByMonth[d.date.substring(0, 7)] = d.cpi;
        });
        (this.raw.cpi || []).forEach(d => {
            if (d.value && d.value > 0) cpiByMonth[d.date.substring(0, 7)] = d.value;
        });

        const earningsModel = this.buildMonthlyEarningsLookup();
        const dividendByMonth = {};
        shiller.forEach(d => {
            if (d.dividend != null && d.dividend >= 0) {
                dividendByMonth[d.date.substring(0, 7)] = d.dividend;
            }
        });

        // Estimate payout ratio from recent Shiller data for months beyond Shiller
        const shillerSorted = [...shiller].filter(d => d.earnings > 0 && d.dividend != null)
            .sort((a, b) => a.date.localeCompare(b.date));
        let lastPayoutRatio = 0.4;
        if (shillerSorted.length >= 12) {
            const recent = shillerSorted.slice(-12);
            const avgE = recent.reduce((s, d) => s + d.earnings, 0) / recent.length;
            const avgD = recent.reduce((s, d) => s + d.dividend, 0) / recent.length;
            if (avgE > 0) lastPayoutRatio = Math.min(1, Math.max(0, avgD / avgE));
        }

        const monthlySP = this.getBlendedMonthlySP();
        const allMonths = Object.keys(earningsModel.lookup).sort();
        if (allMonths.length === 0) {
            this.processed.pie = [];
            return;
        }

        const cpiSorted = Object.entries(cpiByMonth).sort((a, b) => a[0].localeCompare(b[0]));
        const latestCPI = cpiSorted.length > 0 ? cpiSorted[cpiSorted.length - 1][1] : null;
        if (!latestCPI) {
            this.processed.pie = [];
            return;
        }

        // Compute integrated equity: cumulative inflation-adjusted retained earnings
        // Skip the first 50 years (600 months) of accumulation — IE starts near zero
        // and takes decades to build up, producing misleadingly high early P/IE values.
        const integratedEquityByMonth = {};
        let cumulativeIE = 0;
        let monthCount = 0;
        const MIN_ACCUMULATION_MONTHS = 600;

        for (const month of allMonths) {
            const e = earningsModel.lookup[month];
            if (!e || e <= 0) continue;
            const d = dividendByMonth[month] ?? (e * lastPayoutRatio);
            const retained = Math.max(0, e - d) / 12;
            const cpiThen = cpiByMonth[month];
            if (!cpiThen || cpiThen <= 0) continue;
            const realRetained = retained * (latestCPI / cpiThen);
            cumulativeIE += realRetained;
            monthCount++;
            if (cumulativeIE > 0 && monthCount >= MIN_ACCUMULATION_MONTHS) {
                integratedEquityByMonth[month] = cumulativeIE;
            }
        }

        const pie = [];
        // Nowcast cutoff: last month with actual Shiller earnings (not just any row)
        const confirmedEarningsMonths = shiller
            .filter(d => d.earnings && d.earnings > 0)
            .map(d => d.date.substring(0, 7));
        const confirmedCutoff = confirmedEarningsMonths.length > 0
            ? confirmedEarningsMonths.sort().slice(-1)[0] : null;

        for (const sp of monthlySP) {
            const monthKey = sp.date.substring(0, 7);
            const ie = integratedEquityByMonth[monthKey];
            if (!ie || ie <= 0 || !sp.value || sp.value <= 0) continue;
            // IE is in latestCPI dollars — adjust price to the same real basis
            const cpi = cpiByMonth[monthKey] || latestCPI;
            const realPrice = sp.value * (latestCPI / cpi);
            pie.push({
                date: sp.date,
                value: parseFloat((realPrice / ie).toFixed(4)),
                nowcast: !confirmedCutoff || monthKey > confirmedCutoff,
            });
        }

        pie.sort((a, b) => a.date.localeCompare(b.date));
        this.processed.pie = pie;
    },

    // ─── Helpers ──────────────────────────────────────────────────────

    // Blended monthly S&P 500: Shiller historical + Yahoo recent (for CAPE/PIE/backtest)
    // Yahoo daily data only covers ~35 years; Shiller provides monthly back to 1871.
    getBlendedMonthlySP() {
        const monthly = {};
        // Layer 1: Shiller historical S&P prices
        (this.raw.shiller || []).forEach(d => {
            if (d.sp500 && d.sp500 > 0) {
                monthly[d.date.substring(0, 7)] = { date: d.date, value: d.sp500 };
            }
        });
        // Layer 2: Yahoo recent (overwrites Shiller for overlapping months — more current)
        (this.raw.sp500 || []).forEach(d => {
            const key = d.date.substring(0, 7);
            monthly[key] = d;
        });
        return Object.values(monthly).sort((a, b) => a.date.localeCompare(b.date));
    },

    // Compute mean and standard deviation for a processed series (non-nowcast values only)
    getSeriesStats(seriesName) {
        const data = this.processed[seriesName];
        if (!data || data.length === 0) return null;
        const confirmed = data.filter(d => !d.nowcast).map(d => d.value);
        if (confirmed.length < 2) return null;
        const mean = confirmed.reduce((s, v) => s + v, 0) / confirmed.length;
        const variance = confirmed.reduce((s, v) => s + (v - mean) ** 2, 0) / confirmed.length;
        const stddev = Math.sqrt(variance);
        return { mean, stddev, count: confirmed.length };
    },

    // Compute stats using only data up to dateStr, optionally within a rolling window
    // windowMonths=0 means full history up to dateStr
    // Always reduces to monthly values first, so windowMonths is interpreted in actual months
    // (otherwise daily series like VIX would give 60 days = 3 months instead of 60 months)
    getSeriesStatsAsOf(seriesName, dateStr, windowMonths = 0) {
        const data = this.processed[seriesName];
        if (!data || data.length === 0) return null;

        const monthly = this.getMonthlyValues(data.filter(d => !d.nowcast && d.date <= dateStr));
        let values = monthly.map(d => d.value);
        if (windowMonths > 0 && values.length > windowMonths) {
            values = values.slice(-windowMonths);
        }
        if (values.length < 12) return null; // need at least 12 monthly data points

        const mean = values.reduce((s, v) => s + v, 0) / values.length;
        const variance = values.reduce((s, v) => s + (v - mean) ** 2, 0) / values.length;
        const stddev = Math.sqrt(variance);
        if (stddev === 0) return null;
        return { mean, stddev, count: values.length };
    },

    // Pre-compute rolling stats lookup for efficient backtesting
    // Returns { 'YYYY-MM': {mean, stddev}, ... }
    // Reduces to monthly first so windowMonths is in actual months (matters for daily series like VIX)
    buildRollingStatsLookup(seriesName, windowMonths = 0) {
        const data = this.processed[seriesName];
        if (!data || data.length === 0) return {};

        const confirmed = this.getMonthlyValues(data.filter(d => !d.nowcast));
        const lookup = {};

        for (let i = 0; i < confirmed.length; i++) {
            const startIdx = windowMonths > 0 ? Math.max(0, i + 1 - windowMonths) : 0;
            const slice = confirmed.slice(startIdx, i + 1).map(d => d.value);
            if (slice.length < 12) continue;

            const mean = slice.reduce((s, v) => s + v, 0) / slice.length;
            const variance = slice.reduce((s, v) => s + (v - mean) ** 2, 0) / slice.length;
            const stddev = Math.sqrt(variance);
            if (stddev === 0) continue;

            const monthKey = confirmed[i].date.substring(0, 7);
            lookup[monthKey] = { mean, stddev, count: slice.length };
        }
        return lookup;
    },

    _median(values) {
        if (!values || values.length === 0) return null;
        const sorted = [...values].sort((a, b) => a - b);
        const mid = Math.floor(sorted.length / 2);
        return sorted.length % 2 === 0 ? (sorted[mid - 1] + sorted[mid]) / 2 : sorted[mid];
    },

    // Build monthly earnings lookup: Shiller historical + growth-rate projection
    buildMonthlyEarningsLookup() {
        const shiller = this.raw.shiller || [];
        const lookup = {};

        // Shiller historical earnings (most authoritative, monthly from 1871)
        shiller.forEach(d => {
            if (d.earnings && d.earnings > 0) lookup[d.date.substring(0, 7)] = d.earnings;
        });

        // Project forward from last known earnings using growth rate
        const monthKeys = Object.keys(lookup).sort();
        if (monthKeys.length > 0) {
            const latestSPDate = (this.raw.sp500 || []).slice(-1)[0]?.date;
            if (latestSPDate) {
                const lastKey = monthKeys[monthKeys.length - 1];
                const lastVal = lookup[lastKey];
                if (lastVal && lastVal > 0) {
                    const growthSamples = [];
                    for (let i = Math.max(12, monthKeys.length - 36); i < monthKeys.length; i++) {
                        const cur = lookup[monthKeys[i]];
                        const prev = lookup[monthKeys[i - 12]];
                        if (cur && prev && prev > 0) growthSamples.push((cur / prev) - 1);
                    }
                    const annualGrowth = growthSamples.length > 0
                        ? growthSamples.reduce((sum, g) => sum + g, 0) / growthSamples.length
                        : 0;

                    const end = new Date(latestSPDate);
                    let cursor = new Date(`${lastKey}-01T00:00:00Z`);
                    while (cursor < end) {
                        cursor.setUTCMonth(cursor.getUTCMonth() + 1);
                        const mk = cursor.toISOString().substring(0, 7);
                        if (lookup[mk]) continue;
                        const monthsDiff = (cursor.getUTCFullYear() - parseInt(lastKey.substring(0, 4), 10)) * 12
                            + (cursor.getUTCMonth() - (parseInt(lastKey.substring(5, 7), 10) - 1));
                        const projected = lastVal * Math.pow(1 + annualGrowth, monthsDiff / 12);
                        if (projected > 0) lookup[mk] = projected;
                    }
                }
            }
        }

        return { lookup, hasFreshFeed: false };
    },

    getMonthlyValues(data) {
        const monthly = {};
        data.forEach(d => {
            const key = d.date.substring(0, 7);
            monthly[key] = d;
        });
        return Object.values(monthly).sort((a, b) => a.date.localeCompare(b.date));
    },

    getLatest(seriesName) {
        const data = this.processed[seriesName];
        if (!data || data.length === 0) return null;
        return data[data.length - 1];
    },

    getLatestConfirmed(seriesName) {
        const data = this.processed[seriesName];
        if (!data || data.length === 0) return null;
        for (let i = data.length - 1; i >= 0; i--) {
            if (!data[i].nowcast) return data[i];
        }
        return data[0];
    },

    // The same day `months` calendar months earlier, held to that month's last day:
    // 2026-03-31 less 1 month is 2026-02-28. Date.setMonth() rolls over to 2026-03-03
    // instead, which let month-end decisions read a month not yet published.
    _monthsBefore(dateStr, months) {
        const [y, m, d] = dateStr.split('-').map(Number);
        const last = new Date(Date.UTC(y, m - months, 0)).getUTCDate();
        return new Date(Date.UTC(y, m - 1 - months, Math.min(d, last))).toISOString().substring(0, 10);
    },

    getLaggedValue(seriesName, dateStr, lagMonths) {
        const data = this.processed[seriesName];
        if (!data || data.length === 0) return null;

        const targetStr = this._monthsBefore(dateStr, lagMonths);

        let result = null;
        for (const d of data) {
            if (d.nowcast) continue;
            if (d.date <= targetStr) {
                result = d;
            } else {
                break;
            }
        }
        return result;
    },
};
