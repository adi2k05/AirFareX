/* ==========================================================================
   AirFareX Dashboard Client (Fast RAM Bundle + Background Tab Prefetch)
   Restores original Overview typography, Leaflet route arcs & aircraft flight.
   ========================================================================== */

const API_CACHE_TTL_MS = 300000;

const state = {
    currentTab: "overview",
    tabDataCache: {},
    renderedTabs: {},
    rawPage: 1,
    rawPageSize: 50,
    overviewData: null,
    chartTypes: {
        mospi: "bar",
        routes: "bar",
    },
};

const PLOT_LAYOUT_BASE = {
    paper_bgcolor: "rgba(0,0,0,0)",
    plot_bgcolor: "rgba(255,255,255,0.65)",
    font: { family: '-apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif', color: "#172033", size: 13 },
    margin: { l: 60, r: 35, t: 45, b: 55 },
    dragmode: false,
    hovermode: "closest",
    hoverlabel: {
        bgcolor: "#102b46",
        bordercolor: "#7cc0ff",
        font: {
            family: '-apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif',
            color: "#ffffff",
            size: 12,
        },
    },
    xaxis: {
        gridcolor: "#e2e8f0",
        zeroline: false,
        fixedrange: true,
    },
    yaxis: {
        gridcolor: "#e2e8f0",
        zeroline: false,
        fixedrange: true,
    },
    legend: { orientation: "h", y: -0.22 },
};

function setText(id, val) {
    const el = document.getElementById(id);
    if (el) el.textContent = val ?? "—";
}

function fmtNum(val, digits = 2) {
    if (val === null || val === undefined || Number.isNaN(Number(val))) return "—";
    return Number(val).toLocaleString("en-IN", {
        minimumFractionDigits: digits,
        maximumFractionDigits: digits,
    });
}

function fmtInt(val) {
    if (val === null || val === undefined || Number.isNaN(Number(val))) return "—";
    return Math.round(Number(val)).toLocaleString("en-IN");
}

function fmtPct(val) {
    if (val === null || val === undefined || Number.isNaN(Number(val))) return "—";
    const n = Number(val);
    return `${n > 0 ? "+" : ""}${n.toFixed(2)}%`;
}

function showLoading(show) {
    const el = document.getElementById("loading-badge");
    if (el) el.style.display = show ? "flex" : "none";
}

async function apiGet(endpoint, params = {}) {
    const url = new URL(endpoint, window.location.origin);
    for (const [k, v] of Object.entries(params)) {
        if (Array.isArray(v)) {
            v.forEach(x => url.searchParams.append(k, x));
        } else if (v !== null && v !== undefined && v !== "") {
            url.searchParams.set(k, v);
        }
    }
    const key = url.toString();
    const cached = state.tabDataCache[key];
    if (cached && cached.promise) return cached.promise;
    if (cached && cached.data !== undefined && Date.now() - cached.savedAt < API_CACHE_TTL_MS) {
        return cached.data;
    }

    const req = fetch(key).then(res => {
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        return res.json();
    });
    state.tabDataCache[key] = { promise: req, savedAt: Date.now() };

    try {
        const data = await req;
        state.tabDataCache[key] = { data, savedAt: Date.now() };
        return data;
    } catch (err) {
        delete state.tabDataCache[key];
        throw err;
    }
}

function renderTable(containerId, records, columns = null) {
    const container = document.getElementById(containerId);
    if (!container) return;
    if (!records || !records.length) {
        container.innerHTML = `<div class="st-alert st-alert-info"><span>ℹ️</span><span>No records available.</span></div>`;
        return;
    }

    const cols = columns || Object.keys(records[0]);
    const thead = cols
        .map(c => `<th>${c.replace(/_/g, " ").replace(/\b\w/g, l => l.toUpperCase())}</th>`)
        .join("");
    const tbody = records
        .map(row => {
            const tds = cols
                .map(c => {
                    let v = row[c];
                    if (v === null || v === undefined) v = "—";
                    else if (typeof v === "number") {
                        v = Number.isInteger(v) ? v.toLocaleString("en-IN") : v.toFixed(2);
                    }
                    return `<td>${v}</td>`;
                })
                .join("");
            return `<tr>${tds}</tr>`;
        })
        .join("");

    container.innerHTML = `
        <div class="st-dataframe-container">
            <div class="st-dataframe-scroll">
                <table class="st-dataframe">
                    <thead><tr>${thead}</tr></thead>
                    <tbody>${tbody}</tbody>
                </table>
            </div>
        </div>`;
}

function plotChart(containerId, traces, extraLayout = {}) {
    const el = document.getElementById(containerId);
    if (!el || !window.Plotly) return;
    const layout = {
        ...PLOT_LAYOUT_BASE,
        ...extraLayout,
        dragmode: false,
        hoverlabel: {
            ...PLOT_LAYOUT_BASE.hoverlabel,
            ...(extraLayout.hoverlabel || {}),
        },
        xaxis: {
            ...PLOT_LAYOUT_BASE.xaxis,
            ...(extraLayout.xaxis || {}),
            fixedrange: true,
        },
        yaxis: {
            ...PLOT_LAYOUT_BASE.yaxis,
            ...(extraLayout.yaxis || {}),
            fixedrange: true,
        },
    };
    Plotly.react(el, traces, layout, {
        responsive: true,
        displayModeBar: false,
        scrollZoom: false,
        doubleClick: false,
    });
}

function buildSeriesTrace({ x, y, name, kind, color, fillColor, customdata, hovertemplate, fmtLabel }) {
    if (kind === "bar") {
        return {
            x,
            y,
            customdata,
            name,
            type: "bar",
            text: y.map(v => (v != null && !Number.isNaN(Number(v)) ? (fmtLabel ? fmtLabel(Number(v)) : Number(v).toFixed(1)) : "")),
            textposition: "outside",
            cliponaxis: false,
            marker: {
                color,
                line: { color: "#16243a", width: 1.2 },
            },
            hovertemplate,
        };
    }

    return {
        x,
        y,
        customdata,
        name,
        type: "scatter",
        mode: "lines+markers",
        fill: kind === "area" ? "tozeroy" : "none",
        fillcolor: kind === "area" ? fillColor : undefined,
        line: { color, width: 2.6 },
        marker: { size: 7, color, line: { color: "#ffffff", width: 1.4 } },
        hovertemplate,
    };
}

function renderOverviewSwitchableCharts(data) {
    // 1. MoSPI CPI 2024 Benchmark Overlay (Bar / Line / Area)
    const bench = (data.monthly_benchmark || []).filter(r => r.month >= "2026-08");
    const mospiKind = state.chartTypes.mospi || "bar";
    const bMonths = bench.map(r => r.month);
    const bMospi = bench.map(r => r.mospi_rebased_sep100);
    const bApix = bench.map(r => r.apix_21);

    plotChart(
        "ov-mospi-chart",
        [
            buildSeriesTrace({
                x: bMonths,
                y: bMospi,
                name: "MoSPI CPI (Rebased Sep=100)",
                kind: mospiKind,
                color: "#475569",
                fillColor: "rgba(71, 85, 105, 0.14)",
                hovertemplate: "<b>Month: %{x}</b><br>MoSPI Rebased: <b>%{y:.2f}</b><extra></extra>",
            }),
            buildSeriesTrace({
                x: bMonths,
                y: bApix,
                name: "APIx-21 Monthly",
                kind: mospiKind,
                color: "#1d4ed8",
                fillColor: "rgba(29, 78, 216, 0.16)",
                hovertemplate: "<b>Month: %{x}</b><br>APIx-21 Monthly: <b>%{y:.2f}</b><extra></extra>",
            }),
        ],
        {
            barmode: "group",
            bargap: 0.24,
            bargroupgap: 0.10,
            yaxis: { title: "Index (Sep 2026 = 100)", rangemode: "tozero" },
        }
    );

    // 2. Top Corridor Movements (Bar / Line / Area)
    const routePulse = data.route_pulse_table || [];
    const topRoutes = routePulse.slice(0, 10);
    const routesKind = state.chartTypes.routes || "bar";

    plotChart(
        "ov-route-pulse-chart",
        [
            buildSeriesTrace({
                x: topRoutes.map(r => r.route),
                y: topRoutes.map(r => r.route_index_apix21),
                customdata: topRoutes.map(r => [fmtNum(r.weight_pct, 2), fmtPct(r.change_pct)]),
                name: "Route APIx-21",
                kind: routesKind,
                color: "#0d9488",
                fillColor: "rgba(13, 148, 136, 0.16)",
                hovertemplate: "<b>Route: %{x}</b><br>Index: <b>%{y:.2f}</b> · Weight: %{customdata[0]}%<br>Change: %{customdata[1]}<extra></extra>",
            }),
        ],
        {
            bargap: 0.28,
            yaxis: { title: "Route Index", rangemode: "tozero" },
        }
    );
}

async function loadOverviewTab() {
    const data = await apiGet("/api/dashboard/overview");
    state.overviewData = data;
    const k = data.kpis || {};

    setText("ov-latest-index", fmtNum(k.apix_21));
    setText("ov-composite-index", fmtNum(k.apix_composite));
    setText("ov-prev-index", `Prev APIx-21: ${fmtNum(k.previous_index)}`);
    setText("ov-total-obs", fmtInt(k.total_observations));
    setText("ov-total-routes", fmtInt(k.total_routes));
    setText("ov-retention-rate", `${fmtNum(k.retention_rate_percent, 1)}%`);
    setText("ov-source-count", fmtInt(k.source_count));

    const deltaEl = document.getElementById("ov-period-change");
    if (deltaEl) {
        const chg = Number(k.period_change || 0);
        deltaEl.textContent = `${fmtPct(chg)} vs prev day`;
        deltaEl.className = `st-metric-delta ${chg > 0 ? "negative" : chg < 0 ? "positive" : "delta-neutral"}`;
    }

    const callout = document.getElementById("ov-movement-callout");
    if (callout) {
        callout.innerHTML =
            `<span class="live-status-dot"></span><b>Base = 100 (4–30 Sep 2026)</b> · Status: <b>${k.publication_status || "PUBLISH"}</b> · ` +
            `1-Day: <b>${fmtPct(k.period_change)}</b> · 7-Day: <b>${fmtPct(k.change_7d)}</b> · 30-Day: <b>${fmtPct(k.change_30d)}</b>`;
    }

    const daily = (data.overall_table || []).filter(r => r.status === "PUBLISH");
    const dates = daily.map(r => r.collection_date);
    const matchedCounts = daily.map(r => fmtInt(r.matched_quotes));
    const covPcts = daily.map(r => `${fmtNum((Number(r.weight_coverage || 0) * 100), 1)}%`);

    const traces = [
        {
            x: dates,
            y: daily.map(r => r.apix_21),
            customdata: matchedCounts.map((q, idx) => [q, covPcts[idx]]),
            name: "APIx-21 (MoSPI CPI Comparable)",
            type: "scatter",
            mode: "lines+markers",
            line: { color: "#1d4ed8", width: 2.6 },
            marker: { size: 6 },
            hovertemplate: "<b>Date: %{x}</b><br>APIx-21: <b>%{y:.2f}</b><br>Matched Quotes: %{customdata[0]} · Coverage: %{customdata[1]}<extra></extra>",
        },
        {
            x: dates,
            y: daily.map(r => r.apix_composite),
            name: "PS-5 Window Composite",
            type: "scatter",
            mode: "lines+markers",
            line: { color: "#e11d48", width: 2, dash: "dot" },
            marker: { size: 5 },
            hovertemplate: "<b>Date: %{x}</b><br>PS-5 Composite: <b>%{y:.2f}</b><extra></extra>",
        },
    ];
    if (daily.some(r => r.ci_upper_95 != null)) {
        traces.push({
            x: [...dates, ...[...dates].reverse()],
            y: [...daily.map(r => r.ci_upper_95), ...[...daily].reverse().map(r => r.ci_lower_95)],
            fill: "toself",
            fillcolor: "rgba(29, 78, 216, 0.10)",
            line: { color: "transparent" },
            name: "95% Bootstrap CI",
            type: "scatter",
            hoverinfo: "skip",
        });
    }
    plotChart("ov-overall-chart", traces, { yaxis: { title: "Index (Sep 2026 = 100)" } });
    renderTable(
        "ov-overall-table",
        daily.slice().reverse().slice(0, 25),
        ["collection_date", "apix_21", "apix_composite", "routes_present", "weight_coverage", "matched_quotes", "status"]
    );

    renderOverviewSwitchableCharts(data);

    const routePulse = data.route_pulse_table || [];
    renderTable(
        "ov-route-pulse-table",
        routePulse.slice(0, 8),
        ["rank", "route", "weight_pct", "route_index_apix21", "change_pct"]
    );

    const leadRows = (data.lead_table || []).slice().sort((a, b) => Number(a.advance_days) - Number(b.advance_days));
    plotChart(
        "ov-lead-chart",
        [
            {
                x: leadRows.map(r => `T+${r.advance_days}d`),
                y: leadRows.map(r => r.median_fare),
                customdata: leadRows.map(r => fmtInt(r.observations)),
                name: "Median Fare (INR)",
                type: "scatter",
                mode: "lines+markers",
                fill: "tozeroy",
                fillcolor: "rgba(37, 99, 235, 0.10)",
                line: { color: "#2563eb", width: 2.6 },
                marker: { size: 7 },
                hovertemplate: "<b>Window: %{x}</b><br>Median Fare: <b>₹%{y:,.0f}</b><br>Quotes: %{customdata}<extra></extra>",
            },
        ],
        { yaxis: { title: "Median Observed Fare (INR)" } }
    );

    const srcs = (data.source_summary || []).slice().sort((a, b) => Number(b.observations || 0) - Number(a.observations || 0));
    const totalSrcObs = srcs.reduce((acc, s) => acc + Number(s.observations || 0), 0);

    plotChart(
        "ov-source-pie-chart",
        [
            {
                labels: srcs.map(s => s.source),
                values: srcs.map(s => Number(s.observations || 0)),
                type: "pie",
                hole: 0.56,
                sort: false,
                direction: "clockwise",
                domain: { x: [0.06, 0.94], y: [0.22, 0.96] },
                textinfo: "percent",
                textposition: "inside",
                insidetextorientation: "horizontal",
                textfont: { size: 11.5, color: "#ffffff" },
                hovertemplate: "<b>%{label}</b><br>Quotes: <b>%{value:,}</b> (%{percent})<extra></extra>",
            },
        ],
        {
            height: 410,
            margin: { l: 16, r: 16, t: 18, b: 92 },
            annotations: [
                {
                    text: `<b>${fmtInt(totalSrcObs)}</b><br><span style="font-size:11px;color:#64748b;">Clean Quotes</span>`,
                    x: 0.5,
                    y: 0.59,
                    xref: "paper",
                    yref: "paper",
                    showarrow: false,
                    font: { size: 14, color: "#16243a" },
                },
            ],
            legend: {
                orientation: "h",
                x: 0.5,
                xanchor: "center",
                y: -0.06,
                yanchor: "top",
                font: { size: 12, color: "#172033" },
            },
        }
    );

    const q = data.quality || {};
    renderTable("ov-quality-table", q.table || []);
    setText("ov-qa-duplicates", `${fmtNum(q.duplicate_pct, 2)}%`);
    setText("ov-qa-quality", `${fmtNum(q.score, 1)}%`);
}

async function loadIndexAnalyticsTab() {
    const data = await apiGet("/api/dashboard/index-analytics");
    const daily = (data.index_table || []).filter(r => r.status === "PUBLISH");

    plotChart(
        "idx-main-chart",
        [
            {
                x: daily.map(r => r.collection_date),
                y: daily.map(r => r.apix_21),
                name: "APIx-21 (T+21 / Interim)",
                type: "scatter",
                mode: "lines+markers",
                line: { color: "#1d4ed8", width: 2.5 },
                marker: { size: 6 },
                hovertemplate: "<b>Date: %{x}</b><br>APIx-21: <b>%{y:.2f}</b><extra></extra>",
            },
            {
                x: daily.map(r => r.collection_date),
                y: daily.map(r => r.apix_composite),
                name: "PS-5 Composite (T+1..T+45)",
                type: "scatter",
                mode: "lines+markers",
                line: { color: "#e11d48", width: 2 },
                marker: { size: 5 },
                hovertemplate: "<b>Date: %{x}</b><br>PS-5 Composite: <b>%{y:.2f}</b><extra></extra>",
            },
        ],
        { yaxis: { title: "Index Level (Base = 100)" } }
    );

    renderTable("idx-weekly-table", data.weekly_table || []);
    renderTable("idx-monthly-table", (data.mospi_benchmark || {}).comparison_table || data.monthly_table || []);
    renderTable(
        "idx-audit-trail-table",
        (data.audit_trail || []).slice(0, 30),
        ["collection_date", "apix_21", "apix_composite", "routes_present", "weight_coverage", "matched_quotes", "status"]
    );
}

function renderRouteHistorySection(routeHistory) {
    const rows = Array.isArray(routeHistory) ? routeHistory : [];
    const chartEl = document.getElementById("rt-indices-chart");
    const filterEl = document.getElementById("rt-history-filter");
    const tbodyEl = document.getElementById("rt-history-tbody");
    const captionEl = document.getElementById("rt-history-caption");

    if (!chartEl || !rows.length) return;

    // 1. Group & sort records by route for multi-line Plotly chart
    const byRoute = new Map();
    for (const r of rows) {
        if (!r.route || r.route_index_apix21 == null) continue;
        if (!byRoute.has(r.route)) byRoute.set(r.route, []);
        byRoute.get(r.route).push(r);
    }

    const sortedRoutes = Array.from(byRoute.keys()).sort();
    const traces = sortedRoutes.map(rt => {
        const pts = byRoute
            .get(rt)
            .slice()
            .sort((a, b) => String(a.collection_date).localeCompare(String(b.collection_date)));

        return {
            type: "scatter",
            mode: "lines",
            name: rt,
            x: pts.map(p => p.collection_date),
            y: pts.map(p => p.route_index_apix21),
            customdata: pts.map(p => [p.matched_items ?? 0, p.route_index_ps5 ?? "—"]),
            line: { width: 1.8 },
            hovertemplate:
                "<b>%{fullData.name}</b><br>" +
                "Date: %{x}<br>" +
                "APIx-21 Index: <b>%{y:.2f}</b><br>" +
                "PS-5 Index: %{customdata[1]}<br>" +
                "Matched Items: %{customdata[0]:,}<extra></extra>",
        };
    });

    plotChart(
        "rt-indices-chart",
        traces,
        {
            height: 460,
            margin: { l: 64, r: 120, t: 24, b: 54 },
            xaxis: { title: "Collection Date", showgrid: false },
            yaxis: { title: "Route Index (Sep 2026 = 100)", zeroline: false },
            hovermode: "closest",
            shapes: [
                {
                    type: "line",
                    xref: "paper",
                    x0: 0,
                    x1: 1,
                    y0: 100,
                    y1: 100,
                    line: { color: "#94a3b8", width: 1, dash: "dot" },
                },
            ],
            legend: {
                title: { text: "Route" },
                orientation: "v",
                x: 1.02,
                y: 1,
                font: { size: 11 },
            },
        }
    );

    // 2. Populate Route Index Data Explorer selector & table
    if (!filterEl || !tbodyEl) return;

    const prevSelection = filterEl.value || "ALL";
    filterEl.innerHTML =
        '<option value="ALL">All Routes</option>' +
        sortedRoutes.map(rt => `<option value="${rt}">${rt.replace("-", " → ")}</option>`).join("");
    if (sortedRoutes.includes(prevSelection)) filterEl.value = prevSelection;

    const sortedTableRows = rows.slice().sort((a, b) => {
        const routeCmp = String(a.route).localeCompare(String(b.route));
        if (routeCmp !== 0) return routeCmp;
        return String(b.collection_date).localeCompare(String(a.collection_date));
    });

    const renderRows = selectedRoute => {
        const filtered =
            selectedRoute === "ALL"
                ? sortedTableRows
                : sortedTableRows.filter(r => r.route === selectedRoute);

        tbodyEl.innerHTML = filtered
            .map(r => {
                const routeLabel = String(r.route || "").replace("-", " → ");
                const apix = r.route_index_apix21 != null ? Number(r.route_index_apix21).toFixed(2) : "—";
                const ps5 = r.route_index_ps5 != null ? Number(r.route_index_ps5).toFixed(2) : "—";
                const rel = r.route_rel_apix21 != null ? Number(r.route_rel_apix21).toFixed(2) : "—";
                const items = r.matched_items != null ? Number(r.matched_items).toLocaleString("en-IN") : "—";
                const imputed = r.imputed_cells != null ? r.imputed_cells : 0;

                return `
                    <tr>
                        <td style="padding: 8px 12px; border-bottom: 1px solid #f1f5f9;">${r.collection_date ?? "—"}</td>
                        <td style="padding: 8px 12px; border-bottom: 1px solid #f1f5f9; font-weight: 600;">${routeLabel}</td>
                        <td style="padding: 8px 12px; border-bottom: 1px solid #f1f5f9; text-align: right;">${apix}</td>
                        <td style="padding: 8px 12px; border-bottom: 1px solid #f1f5f9; text-align: right;">${ps5}</td>
                        <td style="padding: 8px 12px; border-bottom: 1px solid #f1f5f9; text-align: right;">${rel}</td>
                        <td style="padding: 8px 12px; border-bottom: 1px solid #f1f5f9; text-align: right;">${items}</td>
                        <td style="padding: 8px 12px; border-bottom: 1px solid #f1f5f9; text-align: right;">${imputed}</td>
                    </tr>`;
            })
            .join("");

        if (captionEl) {
            captionEl.textContent = `Showing ${filtered.length.toLocaleString("en-IN")} route-index records. Use the route selector above to inspect a specific route.`;
        }
    };

    filterEl.onchange = () => renderRows(filterEl.value);
    renderRows(filterEl.value);
}

async function loadRouteIntelligenceTab() {
    const data = await apiGet("/api/dashboard/route-intelligence");
    const k = data.kpis || {};
    setText("rt-analysed", fmtInt(k.routes_analysed));
    setText("rt-largest-inc", k.largest_increase || "—");
    setText("rt-largest-dec", k.largest_decrease || "—");
    setText("rt-median-idx", fmtNum(k.median_route_index));

    renderRouteHistorySection(data.route_history || []);

    const cells = data.heatmap_table || [];
    const routes = [...new Set(cells.map(c => c.route))].sort();
    const windows = [...new Set(cells.map(c => Number(c.advance_days)))].sort((a, b) => a - b);
    const lookup = {};
    cells.forEach(c => {
        lookup[`${c.route}_${Number(c.advance_days)}`] = c.median_fare;
    });
    const zMatrix = routes.map(rt => windows.map(w => lookup[`${rt}_${w}`] ?? null));

    plotChart(
        "rt-heatmap-chart",
        [
            {
                z: zMatrix,
                x: windows.map(w => `T+${w}`),
                y: routes,
                type: "heatmap",
                colorscale: [
                    [0.0, "#f2f7fe"],
                    [0.25, "#dbeafe"],
                    [0.5, "#93c5fd"],
                    [0.75, "#4b91f1"],
                    [1.0, "#1e56c5"],
                ],
                xgap: 0,
                ygap: 0,
                text: zMatrix.map(row => row.map(v => (v ? `₹${Math.round(v).toLocaleString("en-IN")}` : ""))),
                texttemplate: "%{text}",
                textfont: { size: 11.5, color: "#16243a" },
                colorbar: {
                    title: { text: "Median Fare (INR)", font: { size: 11.5, color: "#475569" } },
                    thickness: 14,
                    outlinewidth: 0,
                },
                hovertemplate: "<b>Route: %{y}</b> · <b>Window: %{x}</b><br>Median Fare: <b>₹%{z:,.0f}</b><extra></extra>",
            },
        ],
        {
            height: 860,
            margin: { l: 92, r: 40, t: 24, b: 48 },
            xaxis: { side: "bottom" },
            yaxis: { autorange: "reversed" },
        }
    );

    renderTable(
        "rt-ranking-table",
        data.ranking_table || [],
        ["rank", "route", "dgca_fy25_26_passengers", "weight_pct", "route_index_apix21", "route_index_ps5", "change_pct", "matched_items"]
    );

    const sel = document.getElementById("route-explorer-select");
    if (sel && sel.options.length <= 1) {
        (data.explorer_routes || []).forEach(rt => {
            const opt = document.createElement("option");
            opt.value = rt;
            opt.textContent = rt;
            sel.appendChild(opt);
        });
    }
    await loadRouteExplorerRecords();
}

async function loadRouteExplorerRecords() {
    const sel = document.getElementById("route-explorer-select");
    const route = sel ? sel.value : "All Routes";
    const res = await apiGet("/api/dashboard/route-explorer", { route });
    renderTable(
        "rt-explorer-table",
        (res.items || []).slice().reverse().slice(0, 50),
        ["collection_date", "route", "route_index_apix21", "route_index_ps5", "matched_items", "imputed_cells"]
    );
}

async function loadLeadTimeTab() {
    const data = await apiGet("/api/dashboard/lead-time");
    const series = data.chart_table || [];
    const windows = [...new Set(series.map(r => Number(r.advance_days)))].sort((a, b) => a - b);

    const traces = windows.map(w => {
        const sub = series.filter(r => Number(r.advance_days) === w);
        const label = `T+${w} Days`;
        return {
            x: sub.map(r => r.collection_date),
            y: sub.map(r => r.airfare_index),
            customdata: sub.map(r => [label, fmtInt(r.matched_items)]),
            name: label,
            type: "scatter",
            mode: "lines+markers",
            marker: { size: 5.5 },
            hovertemplate: "<b>Date: %{x}</b> · <b>%{customdata[0]}</b><br>Stratum Index: <b>%{y:.2f}</b><br>Matched Items: %{customdata[1]}<extra></extra>",
        };
    });
    plotChart("lead-main-chart", traces, { yaxis: { title: "Window Stratum Index (Sep = 100)" } });

    renderTable("lead-snapshot-table", data.snapshot_table || []);

    const advSel = document.getElementById("lead-filter-advance");
    if (advSel && advSel.options.length <= 1) {
        (data.lead_options || []).forEach(d => {
            const opt = document.createElement("option");
            opt.value = String(d);
            opt.textContent = `T+${d} Days`;
            advSel.appendChild(opt);
        });
    }
    const rtSel = document.getElementById("lead-filter-route");
    if (rtSel && rtSel.options.length <= 1) {
        (data.route_options || []).forEach(rt => {
            const opt = document.createElement("option");
            opt.value = rt;
            opt.textContent = rt;
            rtSel.appendChild(opt);
        });
    }
    await loadLeadTimeExplorerRecords();
}

async function loadLeadTimeExplorerRecords() {
    const adv = document.getElementById("lead-filter-advance")?.value || "All Lead Times";
    const rt = document.getElementById("lead-filter-route")?.value || "All Routes";
    const res = await apiGet("/api/dashboard/lead-time-explorer", { lead_time: adv, route: rt });
    renderTable("lead-explorer-table", (res.items || []).slice(0, 60));
}

async function loadChannelsTab() {
    const data = await apiGet("/api/dashboard/channels");
    const chList = data.channel_summary || [];
    const direct = chList.find(c => c.channel_type === "Airline Direct") || {};
    const ota = chList.find(c => c.channel_type === "OTA Aggregator") || {};

    setText("ch-direct-median", direct.median_fare ? `₹${fmtInt(direct.median_fare)}` : "—");
    setText("ch-direct-share", direct.share_pct ? `${fmtNum(direct.share_pct, 1)}% of clean quotes` : "—");
    setText("ch-ota-median", ota.median_fare ? `₹${fmtInt(ota.median_fare)}` : "—");
    setText("ch-ota-share", ota.share_pct ? `${fmtNum(ota.share_pct, 1)}% of clean quotes` : "—");

    const spreads = data.route_spread || [];
    if (spreads.length) {
        const avgSpread = spreads.reduce((acc, r) => acc + Number(r.spread_inr || 0), 0) / spreads.length;
        setText("ch-mean-spread", `${avgSpread >= 0 ? "+" : ""}₹${fmtInt(avgSpread)}`);
    }

    plotChart(
        "ch-spread-chart",
        [
            {
                x: spreads.map(r => r.route),
                y: spreads.map(r => r["Airline Direct"]),
                name: "Airline Direct Median (INR)",
                type: "bar",
                marker: { color: "#0284c7", line: { color: "#16243a", width: 1.2 } },
                hovertemplate: "<b>Route: %{x}</b><br>Direct Median: <b>₹%{y:,.0f}</b><extra></extra>",
            },
            {
                x: spreads.map(r => r.route),
                y: spreads.map(r => r["OTA Aggregator"]),
                name: "OTA Aggregator Median (INR)",
                type: "bar",
                marker: { color: "#f97316", line: { color: "#16243a", width: 1.2 } },
                hovertemplate: "<b>Route: %{x}</b><br>OTA Median: <b>₹%{y:,.0f}</b><extra></extra>",
            },
        ],
        { barmode: "group", yaxis: { title: "Median Fare (INR)" } }
    );

    renderTable("ch-sources-table", data.source_summary || []);
    renderTable("ch-spread-table", spreads);
}

async function loadDataQualityTab() {
    const data = await apiGet("/api/dashboard/data-quality");
    const k = data.kpis || {};
    const h = data.hygiene_breakdown || {};
    const anom = data.anomalies || {};

    setText("dq-total-obs", fmtInt(k.total_observations));
    setText("dq-item-days", fmtInt(h.item_day_rows));
    setText("dq-connecting-pct", `${fmtNum(h.connecting_removed_pct, 2)}%`);
    setText("dq-junk-pct", `${fmtNum(h.junk_and_multi_removed_pct, 2)}%`);
    setText("dq-score", `${fmtNum(k.quality_score, 1)}%`);

    const hygieneRows = [
        { Stage: "Raw Input Quotes", Count: h.raw_rows, Share: "100.00%" },
        { Stage: "Removed: Multi-Airline Strings", Count: h.removed_multi_airline, Share: `${fmtNum((h.removed_multi_airline / Math.max(h.raw_rows, 1)) * 100, 2)}%` },
        { Stage: "Removed: Junk Airline Labels", Count: h.removed_junk_airline, Share: `${fmtNum((h.removed_junk_airline / Math.max(h.raw_rows, 1)) * 100, 2)}%` },
        { Stage: "Removed: Connecting Itineraries", Count: h.removed_connecting, Share: `${fmtNum(h.connecting_removed_pct, 2)}%` },
        { Stage: "Removed: Exact Duplicates", Count: h.removed_duplicates, Share: `${fmtNum((h.removed_duplicates / Math.max(h.raw_rows, 1)) * 100, 2)}%` },
        { Stage: "Removed: Extreme Outliers (<0.2x or >5x)", Count: h.removed_outliers, Share: `${fmtNum((h.removed_outliers / Math.max(h.raw_rows, 1)) * 100, 2)}%` },
        { Stage: "Sold-Out / Cancelled Logged", Count: h.sold_out_or_cancelled_count, Share: "Tracked separately" },
        { Stage: "Final Clean Nonstop Quotes", Count: h.final_clean_rows, Share: `${fmtNum(h.retention_rate_pct, 2)}%` },
    ];
    renderTable("dq-hygiene-table", hygieneRows);

    setText("anom-count", fmtInt(anom.count));
    setText("anom-rate", `${fmtNum(anom.rate, 2)}%`);
    setText("anom-reviewed", fmtInt(anom.reviewed));
    renderTable("anom-table", (anom.flagged || []).slice(0, 50));
}

async function loadSourceHealthTab() {
    const data = await apiGet("/api/dashboard/source-health");
    const k = data.kpis || {};
    const srcs = data.coverage_table || [];

    setText("sh-total-obs", fmtInt(k.total_observations));
    setText("sh-obs-sources", fmtInt(k.observed_sources));
    setText("sh-coverage", `${fmtNum(k.source_coverage_pct, 1)}%`);
    setText("sh-largest-share", `${fmtNum(k.largest_source_share, 1)}%`);

    plotChart(
        "sh-share-chart",
        [
            {
                x: srcs.map(s => s.source),
                y: srcs.map(s => s.observations),
                customdata: srcs.map(s => [fmtNum(s.share_pct, 2), fmtInt(s.median_fare)]),
                type: "bar",
                marker: { color: "#2563eb", line: { color: "#16243a", width: 1.2 } },
                hovertemplate: "<b>Source: %{x}</b><br>Quotes: <b>%{y:,}</b> (%{customdata[0]}%)<br>Median Fare: ₹%{customdata[1]}<extra></extra>",
            },
        ],
        { yaxis: { title: "Clean Nonstop Observations" } }
    );
    renderTable("sh-coverage-table", srcs);
}

async function loadRawExplorerTab() {
    const res = await apiGet("/api/observations", {
        page: state.rawPage,
        page_size: state.rawPageSize,
    });
    setText("raw-matching-obs", fmtInt(res.total));
    setText("raw-page-indicator", `${res.page} / ${res.total_pages}`);
    setText("raw-rows-loaded", fmtInt((res.items || []).length));
    setText("raw-page-status", `Page ${res.page} of ${res.total_pages}`);
    renderTable("raw-data-table", res.items || []);
}

async function loadNsoBacktestTab() {
    const data = await apiGet("/api/dashboard/backtest");
    const bt = data.backtest || {};
    const shocks = bt.known_answer_tests || {};
    const replay = bt.replay_test || {};

    setText("bt-flat", shocks.flat_test?.passed ? "✅ PASS (100.0)" : "⚠️ REVIEW");
    setText("bt-5pct", shocks.uniform_5pct_test?.passed ? "✅ PASS (105.0)" : "⚠️ REVIEW");
    setText("bt-route-shock", shocks.single_route_10pct_test?.passed ? "✅ PASS" : "⚠️ REVIEW");
    setText("bt-replay", replay.passed ? "✅ PASS (0.0 drift)" : "⚠️ REVIEW");

    renderTable("bt-mospi-table", (bt.mospi_benchmark || {}).comparison_table || []);
    renderTable("bt-events-table", data.verified_macro_events || []);
}

async function loadAutomationTab() {
    const data = await apiGet("/api/dashboard/automation");
    const banner = document.getElementById("auto-pub-banner");
    if (banner) {
        const ok = data.publication_status === "PUBLISHABLE";
        banner.className = `st-alert ${ok ? "st-alert-success" : "st-alert-warning"}`;
        banner.innerHTML = `<span>${ok ? "✅" : "⚠️"}</span><span><b>Status: ${data.publication_status}</b> · Last Pipeline Build (UTC): ${data.generated_at_utc || "—"}</span>`;
    }

    const gatesEl = document.getElementById("auto-gates-container");
    if (gatesEl) {
        gatesEl.innerHTML = (data.gates || [])
            .map(
                g => `<div class="st-metric">
                    <div class="st-metric-label">${g.label}</div>
                    <div class="st-metric-value" style="font-size:1.25rem; color:${g.status === "PASS" ? "#16a34a" : "#dc2626"};">${g.status}</div>
                </div>`
            )
            .join("");
    }

    renderTable("auto-pipeline-table", data.pipeline_stages || []);
    const metaRows = Object.entries(data.metadata || {})
        .filter(([, v]) => !Array.isArray(v))
        .map(([k, v]) => ({ Parameter: k, Value: String(v) }));
    renderTable("auto-meta-table", metaRows);
}

/* ==========================================================================
   INDIA ROUTE MAP — QUADRATIC BEZIER ARCS & AIRCRAFT ANIMATION
   ========================================================================== */

let indiaMapInstance = null;
let indiaMapRouteLayer = null;
let indiaMapAirportLookup = {};
let indiaMapRoutes = [];
let indiaMapRoutePaths = {};
let indiaMapAircraftMarker = null;
let indiaMapAnimationFrame = null;

function indiaMapBuildArc(origin, destination) {
    const meanLat = (origin.lat + destination.lat) / 2;
    const longitudeScale = Math.max(0.25, Math.cos((meanLat * Math.PI) / 180));

    const x1 = origin.lon * longitudeScale;
    const y1 = origin.lat;
    const x2 = destination.lon * longitudeScale;
    const y2 = destination.lat;

    const dx = x2 - x1;
    const dy = y2 - y1;
    const length = Math.hypot(dx, dy);

    if (!length) {
        return [[origin.lat, origin.lon], [destination.lat, destination.lon]];
    }

    const offset = Math.min(1.65, Math.max(0.38, length * 0.105));
    const controlX = (x1 + x2) / 2 + (-dy / length) * offset;
    const controlY = (y1 + y2) / 2 + (dx / length) * offset;

    const points = [];
    const samples = 64;

    for (let index = 0; index <= samples; index++) {
        const t = index / samples;
        const oneMinus = 1 - t;
        const x = oneMinus * oneMinus * x1 + 2 * oneMinus * t * controlX + t * t * x2;
        const y = oneMinus * oneMinus * y1 + 2 * oneMinus * t * controlY + t * t * y2;
        points.push([y, x / longitudeScale]);
    }

    return points;
}

function indiaMapDistanceKm(origin, destination) {
    if (!origin || !destination) return null;
    const rad = deg => (deg * Math.PI) / 180;
    const dLat = rad(destination.lat - origin.lat);
    const dLon = rad(destination.lon - origin.lon);
    const a =
        Math.sin(dLat / 2) ** 2 +
        Math.cos(rad(origin.lat)) * Math.cos(rad(destination.lat)) * Math.sin(dLon / 2) ** 2;
    return 6371 * 2 * Math.atan2(Math.sqrt(a), Math.sqrt(1 - a));
}

function indiaMapStopAircraft() {
    if (indiaMapAnimationFrame !== null) {
        cancelAnimationFrame(indiaMapAnimationFrame);
        indiaMapAnimationFrame = null;
    }
    if (indiaMapAircraftMarker && indiaMapInstance) {
        indiaMapInstance.removeLayer(indiaMapAircraftMarker);
    }
    indiaMapAircraftMarker = null;
}

function indiaMapStartAircraft(route, points) {
    indiaMapStopAircraft();
    if (!route || !points || points.length < 3 || !indiaMapInstance) return;

    const planeIcon = L.divIcon({
        className: "afx-plane-marker-wrap",
        html: '<div class="afx-plane-glyph" aria-label="Animated aircraft">✈</div>',
        iconSize: [34, 34],
        iconAnchor: [17, 17],
    });

    indiaMapAircraftMarker = L.marker(points[0], {
        pane: "indiaAircraftPane",
        icon: planeIcon,
        keyboard: false,
        interactive: false,
        zIndexOffset: 1000,
    }).addTo(indiaMapInstance);

    let startTime = null;
    const duration = 9500;

    const animate = timestamp => {
        const mapTab = document.getElementById("tab-india-route-map");
        if (!mapTab || !mapTab.classList.contains("active")) {
            indiaMapAnimationFrame = null;
            return;
        }
        if (document.hidden) {
            indiaMapAnimationFrame = requestAnimationFrame(animate);
            return;
        }
        if (startTime === null) startTime = timestamp;

        const progress = ((timestamp - startTime) % duration) / duration;
        const position = progress * (points.length - 1);
        const index = Math.floor(position);
        const fraction = position - index;

        const current = points[index];
        const next = points[Math.min(index + 1, points.length - 1)];
        const previous = points[Math.max(0, index - 1)];

        const lat = current[0] + (next[0] - current[0]) * fraction;
        const lon = current[1] + (next[1] - current[1]) * fraction;

        indiaMapAircraftMarker.setLatLng([lat, lon]);

        const tangentLon = (next[1] - previous[1]) * Math.cos((lat * Math.PI) / 180);
        const tangentScreenLat = -(next[0] - previous[0]);
        const angle = (Math.atan2(tangentScreenLat, tangentLon) * 180) / Math.PI;

        const glyph = indiaMapAircraftMarker.getElement()?.querySelector(".afx-plane-glyph");
        if (glyph) glyph.style.transform = `rotate(${angle}deg)`;

        indiaMapAnimationFrame = requestAnimationFrame(animate);
    };

    indiaMapAnimationFrame = requestAnimationFrame(animate);
}

function indiaMapRenderRoutes() {
    if (!indiaMapInstance || !indiaMapRouteLayer) return;

    indiaMapStopAircraft();
    indiaMapRouteLayer.clearLayers();
    indiaMapRoutePaths = {};

    const select = document.getElementById("afx-map-route-select");
    const selected = select ? select.value : "All Routes";

    const drawRoute = (route, isSelected) => {
        const origin = indiaMapAirportLookup[route.origin];
        const destination = indiaMapAirportLookup[route.destination];
        if (!origin || !destination) return;

        const points = indiaMapBuildArc(origin, destination);
        indiaMapRoutePaths[route.route] = points;

        if (isSelected) {
            L.polyline(points, {
                pane: "indiaRoutesPane",
                color: "#F0D6AC",
                weight: 13,
                opacity: 0.22,
                lineCap: "round",
                lineJoin: "round",
                interactive: false,
            }).addTo(indiaMapRouteLayer);
        }

        const line = L.polyline(points, {
            pane: "indiaRoutesPane",
            color: isSelected ? "#F0D6AC" : "#75AFCB",
            weight: isSelected ? 5.6 : 2.2,
            opacity: isSelected ? 1 : 0.78,
            dashArray: isSelected ? null : "6 7",
            lineCap: "round",
            lineJoin: "round",
        });

        line.bindTooltip(`${route.origin} → ${route.destination} · Index: ${fmtNum(route.route_index)}`);
        line.on("click", () => {
            if (select) {
                select.value = route.route;
                indiaMapRenderRoutes();
            }
        });
        line.addTo(indiaMapRouteLayer);
    };

    if (selected === "All Routes") {
        indiaMapRoutes.forEach(route => drawRoute(route, false));
        setText("afx-map-selected-route", "All routes");
        setText("afx-map-selected-index", "—");
        const demoRoute = indiaMapRoutes.find(r => indiaMapRoutePaths[r.route]?.length >= 3);
        if (demoRoute) {
            indiaMapStartAircraft(demoRoute, indiaMapRoutePaths[demoRoute.route]);
        }
        return;
    }

    indiaMapRoutes.filter(route => route.route !== selected).forEach(route => drawRoute(route, false));
    const selectedRoute = indiaMapRoutes.find(route => route.route === selected);
    if (!selectedRoute) return;

    drawRoute(selectedRoute, true);
    setText("afx-map-selected-route", `${selectedRoute.origin} → ${selectedRoute.destination}`);
    setText("afx-map-selected-index", fmtNum(selectedRoute.route_index));

    indiaMapStartAircraft(selectedRoute, indiaMapRoutePaths[selectedRoute.route]);
    indiaMapLoadRouteDetail(selectedRoute.route);
}

async function indiaMapLoadRouteDetail(route) {
    const d = await apiGet("/api/dashboard/india-route-map/route-detail", { route });
    if (d.empty) return;

    const orig = indiaMapAirportLookup[d.origin];
    const dest = indiaMapAirportLookup[d.destination];
    const dist = indiaMapDistanceKm(orig, dest);

    setText("afx-detail-route-title", `${d.origin} → ${d.destination}`);
    setText("afx-detail-route-subtitle", `${orig?.name || d.origin} → ${dest?.name || d.destination}`);
    setText("afx-detail-collection-date", d.collection_date);
    setText("afx-detail-origin-code", d.origin);
    setText("afx-detail-origin-name", orig ? `${orig.name} · ${orig.city}` : d.origin);
    setText("afx-detail-origin-coords", orig ? `${orig.lat.toFixed(4)}° N, ${orig.lon.toFixed(4)}° E` : "—");
    setText("afx-detail-destination-code", d.destination);
    setText("afx-detail-destination-name", dest ? `${dest.name} · ${dest.city}` : d.destination);
    setText("afx-detail-destination-coords", dest ? `${dest.lat.toFixed(4)}° N, ${dest.lon.toFixed(4)}° E` : "—");
    setText("afx-detail-index", fmtNum(d.route_index));
    setText("afx-detail-previous-index", fmtNum(d.previous_route_index));
    setText("afx-detail-movement", fmtPct(d.change_pct));
    setText("afx-detail-rank", d.route_rank ? `${d.route_rank} of ${d.routes_ranked}` : "—");
    setText("afx-detail-weight", `${fmtNum(d.weight_pct)}%`);
    setText("afx-detail-pax", fmtInt(d.dgca_passengers));
    setText("afx-detail-observations", fmtInt(d.observations));
    setText("afx-detail-distance", dist != null ? `${Math.round(dist).toLocaleString("en-IN")} km` : "—");

    const hist = d.history_table || [];
    plotChart("afx-map-history-chart", [
        {
            x: hist.map(r => r.collection_date),
            y: hist.map(r => r.route_index_apix21 ?? r.route_index),
            name: `${route} Route Index`,
            type: "scatter",
            mode: "lines+markers",
            marker: { size: 6 },
            line: { color: "#1d4ed8" },
            hovertemplate: "<b>Date: %{x}</b><br>Route Index: <b>%{y:.2f}</b><extra></extra>",
        },
    ]);
    renderTable("afx-map-fare-table", d.fare_table || []);
}

async function loadIndiaRouteMapTab() {
    if (!window.L) return;

    const [routeData, outline, states, rivers, loc, airports] = await Promise.all([
        apiGet("/api/dashboard/india-route-map"),
        fetch("/data/india-soi-outline.geojson").then(r => r.json()),
        fetch("/data/india-states.geojson").then(r => r.json()),
        fetch("/data/india-rivers.geojson").then(r => r.json()),
        fetch("/data/india-loc-approx.geojson").then(r => r.json()),
        fetch("/data/india-airports.json").then(r => r.json()),
    ]);

    indiaMapRoutes = routeData.routes || [];
    indiaMapAirportLookup = Object.fromEntries(airports.map(a => [a.code, a]));
    setText("afx-map-route-count", indiaMapRoutes.length);
    setText("afx-map-airport-count", airports.length);

    const sel = document.getElementById("afx-map-route-select");
    if (sel && sel.options.length <= 1) {
        indiaMapRoutes.forEach(r => {
            const opt = document.createElement("option");
            opt.value = r.route;
            opt.textContent = `${r.origin} → ${r.destination}`;
            sel.appendChild(opt);
        });
        sel.addEventListener("change", indiaMapRenderRoutes);
    }

    if (!indiaMapInstance) {
        indiaMapInstance = L.map("afx-india-route-map", {
            zoomControl: true,
            scrollWheelZoom: false,
            doubleClickZoom: false,
            touchZoom: false,
            boxZoom: false,
            dragging: false,
            keyboard: false,
            zoomSnap: 0.2,
            attributionControl: true,
        });

        indiaMapInstance.createPane("indiaOutlinePane").style.zIndex = 380;
        indiaMapInstance.createPane("indiaStatesPane").style.zIndex = 390;
        indiaMapInstance.createPane("indiaRiversPane").style.zIndex = 400;
        indiaMapInstance.createPane("indiaLocPane").style.zIndex = 410;
        indiaMapInstance.createPane("indiaRoutesPane").style.zIndex = 420;
        indiaMapInstance.createPane("indiaAirportsPane").style.zIndex = 430;
        indiaMapInstance.createPane("indiaAircraftPane").style.zIndex = 650;

        const outlineLayer = L.geoJSON(outline, {
            pane: "indiaOutlinePane",
            style: { color: "#E4D6C3", weight: 2.1, opacity: 1, fillColor: "#263440", fillOpacity: 0.98 },
        }).addTo(indiaMapInstance);

        L.geoJSON(states, {
            pane: "indiaStatesPane",
            style: { color: "#C9BBA8", weight: 0.8, opacity: 0.82, fillOpacity: 0 },
        }).addTo(indiaMapInstance);

        L.geoJSON(rivers, {
            pane: "indiaRiversPane",
            style: { color: "#8295A0", weight: 1.1, opacity: 0.9 },
        }).addTo(indiaMapInstance);

        L.geoJSON(loc, {
            pane: "indiaLocPane",
            style: { color: "#D69B70", weight: 2.3, opacity: 0.96, dashArray: "2 7" },
        }).addTo(indiaMapInstance);

        indiaMapRouteLayer = L.layerGroup().addTo(indiaMapInstance);

        airports.forEach(airport => {
            L.circleMarker([airport.lat, airport.lon], {
                pane: "indiaAirportsPane",
                radius: 6.5,
                color: "#F0D6AC",
                weight: 2,
                fillColor: "#F2E7D5",
                fillOpacity: 1,
            })
                .bindTooltip(`${airport.code} · ${airport.city}`, {
                    permanent: true,
                    direction: "right",
                    offset: [7, 0],
                    className: "afx-map-airport-label",
                })
                .addTo(indiaMapInstance);
        });

        const bounds = outlineLayer.getBounds();
        if (bounds.isValid()) {
            indiaMapInstance.fitBounds(bounds, { padding: [6, 6], maxZoom: 5.0 });
        } else {
            indiaMapInstance.setView([22.5, 82], 4.5);
        }
    }

    setTimeout(() => {
        indiaMapInstance.invalidateSize();
        indiaMapRenderRoutes();
    }, 80);
}

const TAB_LOADERS = {
    "overview": loadOverviewTab,
    "index-analytics": loadIndexAnalyticsTab,
    "route-intelligence": loadRouteIntelligenceTab,
    "india-route-map": loadIndiaRouteMapTab,
    "lead-time": loadLeadTimeTab,
    "channels": loadChannelsTab,
    "data-quality": loadDataQualityTab,
    "source-health": loadSourceHealthTab,
    "raw-explorer": loadRawExplorerTab,
    "nso-backtest": loadNsoBacktestTab,
    "automation": loadAutomationTab,
};

async function switchTab(tabId) {
    state.currentTab = tabId;
    document.querySelectorAll(".nav-item").forEach(btn => {
        btn.classList.toggle("active", btn.getAttribute("data-tab") === tabId);
    });
    document.querySelectorAll(".tab-content").forEach(sec => {
        sec.classList.toggle("active", sec.id === `tab-${tabId}`);
    });

    if (tabId !== "india-route-map") {
        indiaMapStopAircraft();
    }

    const loader = TAB_LOADERS[tabId];
    if (!loader) return;
    if (!state.renderedTabs[tabId]) {
        await loader();
        state.renderedTabs[tabId] = true;
    } else if (tabId === "india-route-map" && indiaMapInstance) {
        setTimeout(() => {
            indiaMapInstance.invalidateSize();
            indiaMapRenderRoutes();
        }, 80);
    }
}

function prefetchAllTabsInBackground() {
    const endpoints = [
        "/api/dashboard/index-analytics",
        "/api/dashboard/route-intelligence",
        "/api/dashboard/india-route-map",
        "/api/dashboard/lead-time",
        "/api/dashboard/channels",
        "/api/dashboard/data-quality",
        "/api/dashboard/source-health",
        "/api/dashboard/backtest",
        "/api/dashboard/automation",
    ];
    Promise.allSettled(endpoints.map(ep => apiGet(ep)));
}

async function bootstrap() {
    showLoading(true);
    try {
        const boot = await apiGet("/api/dashboard/bootstrap");
        setText("hdr-headline-index", fmtNum(boot.apix_21));
        setText("hdr-latest-date", boot.latest_date);
        setText("hdr-routes", fmtInt(boot.routes_count));
        setText("hdr-lead-windows", fmtInt(boot.lead_windows_count));

        await switchTab("overview");
        prefetchAllTabsInBackground();
    } finally {
        showLoading(false);
    }
}

window.addEventListener("DOMContentLoaded", () => {
    document.querySelectorAll(".nav-item").forEach(btn => {
        btn.addEventListener("click", () => switchTab(btn.getAttribute("data-tab")));

        // Single-line nav strip: drag-to-scroll + near-edge hover shift arrows
    const navEl = document.getElementById("main-navigation");
    if (navEl && !navEl.parentElement.classList.contains("afx-nav-wrap")) {
        const wrap = document.createElement("div");
        wrap.className = "afx-nav-wrap";
        navEl.parentNode.insertBefore(wrap, navEl);
        wrap.appendChild(navEl);

        const prevBtn = document.createElement("button");
        prevBtn.type = "button";
        prevBtn.className = "afx-nav-shift-btn afx-nav-shift-prev";
        prevBtn.setAttribute("aria-label", "Shift tabs left");
        prevBtn.textContent = "‹";

        const nextBtn = document.createElement("button");
        nextBtn.type = "button";
        nextBtn.className = "afx-nav-shift-btn afx-nav-shift-next";
        nextBtn.setAttribute("aria-label", "Shift tabs right");
        nextBtn.textContent = "›";

        wrap.appendChild(prevBtn);
        wrap.appendChild(nextBtn);

        let shiftRaf = null;
        let shiftDir = 0;

        const updateShiftButtons = () => {
            const maxScroll = Math.max(0, navEl.scrollWidth - navEl.clientWidth);
            const cur = navEl.scrollLeft;
            prevBtn.classList.toggle("is-visible", maxScroll > 4 && cur > 4);
            nextBtn.classList.toggle("is-visible", maxScroll > 4 && cur < maxScroll - 4);
        };

        const stepShift = () => {
            if (shiftDir !== 0) {
                navEl.scrollLeft += shiftDir * 7;
                updateShiftButtons();
                shiftRaf = window.requestAnimationFrame(stepShift);
            } else {
                shiftRaf = null;
            }
        };

        const startShift = dir => {
            shiftDir = dir;
            if (!shiftRaf) shiftRaf = window.requestAnimationFrame(stepShift);
        };

        const stopShift = () => {
            shiftDir = 0;
        };

        wrap.addEventListener("mousemove", e => {
            if (navEl.classList.contains("is-dragging")) return;
            const rect = wrap.getBoundingClientRect();
            const edgeZone = 54;
            const x = e.clientX - rect.left;
            const maxScroll = Math.max(0, navEl.scrollWidth - navEl.clientWidth);

            if (x <= edgeZone && navEl.scrollLeft > 2 && maxScroll > 4) {
                prevBtn.classList.add("is-visible");
                startShift(-1);
            } else if (x >= rect.width - edgeZone && navEl.scrollLeft < maxScroll - 2 && maxScroll > 4) {
                nextBtn.classList.add("is-visible");
                startShift(1);
            } else {
                stopShift();
                updateShiftButtons();
            }
        });

        wrap.addEventListener("mouseleave", () => {
            stopShift();
            updateShiftButtons();
        });

        prevBtn.addEventListener("mouseenter", () => startShift(-1));
        prevBtn.addEventListener("mouseleave", stopShift);
        prevBtn.addEventListener("click", () => {
            navEl.scrollBy({ left: -240, behavior: "smooth" });
        });

        nextBtn.addEventListener("mouseenter", () => startShift(1));
        nextBtn.addEventListener("mouseleave", stopShift);
        nextBtn.addEventListener("click", () => {
            navEl.scrollBy({ left: 240, behavior: "smooth" });
        });

        // Drag-to-move horizontal scrolling
        let isPointerDown = false;
        let startX = 0;
        let startScrollLeft = 0;
        let draggedDistance = 0;

        navEl.addEventListener("mousedown", e => {
            if (e.button !== 0) return;
            isPointerDown = true;
            draggedDistance = 0;
            startX = e.pageX - navEl.offsetLeft;
            startScrollLeft = navEl.scrollLeft;
            navEl.classList.add("is-dragging");
        });

        window.addEventListener("mouseup", () => {
            if (!isPointerDown) return;
            isPointerDown = false;
            navEl.classList.remove("is-dragging");
            if (draggedDistance > 6) {
                navEl.dataset.suppressClick = "1";
                window.setTimeout(() => {
                    delete navEl.dataset.suppressClick;
                }, 50);
            }
        });

        navEl.addEventListener("mousemove", e => {
            if (!isPointerDown) return;
            e.preventDefault();
            const x = e.pageX - navEl.offsetLeft;
            const walk = (x - startX) * 1.25;
            draggedDistance = Math.max(draggedDistance, Math.abs(walk));
            navEl.scrollLeft = startScrollLeft - walk;
            updateShiftButtons();
        });

        navEl.addEventListener(
            "click",
            e => {
                if (navEl.dataset.suppressClick === "1") {
                    e.stopPropagation();
                    e.preventDefault();
                }
            },
            true
        );

        navEl.addEventListener("scroll", updateShiftButtons, { passive: true });
        window.addEventListener("resize", updateShiftButtons);
        window.setTimeout(updateShiftButtons, 120);
    }
    });

    document.querySelectorAll(".afx-chart-type-group").forEach(group => {
        const targetKey = group.getAttribute("data-target");
        group.querySelectorAll(".afx-chart-type-btn").forEach(btn => {
            btn.addEventListener("click", () => {
                const chosenType = btn.getAttribute("data-chart-type");
                state.chartTypes[targetKey] = chosenType;
                group.querySelectorAll(".afx-chart-type-btn").forEach(b => {
                    b.classList.toggle("active", b === btn);
                });
                if (state.overviewData) {
                    renderOverviewSwitchableCharts(state.overviewData);
                }
            });
        });
    });

    document.getElementById("route-explorer-select")?.addEventListener("change", loadRouteExplorerRecords);
    document.getElementById("lead-filter-advance")?.addEventListener("change", loadLeadTimeExplorerRecords);
    document.getElementById("lead-filter-route")?.addEventListener("change", loadLeadTimeExplorerRecords);

    document.getElementById("raw-page-size")?.addEventListener("change", e => {
        state.rawPageSize = Number(e.target.value) || 50;
        state.rawPage = 1;
        loadRawExplorerTab();
    });
    document.getElementById("raw-page-number")?.addEventListener("change", e => {
        state.rawPage = Math.max(1, Number(e.target.value) || 1);
        loadRawExplorerTab();
    });
    document.getElementById("raw-prev-btn")?.addEventListener("click", () => {
        if (state.rawPage > 1) {
            state.rawPage -= 1;
            loadRawExplorerTab();
        }
    });
    document.getElementById("raw-next-btn")?.addEventListener("click", () => {
        state.rawPage += 1;
        loadRawExplorerTab();
    });

    document.getElementById("generate-key-btn")?.addEventListener("click", async () => {
        const org = document.getElementById("key-org-input")?.value || "NSO / RBI Evaluator";
        const email = document.getElementById("key-email-input")?.value || "evaluator@mospi.gov.in";
        const res = await fetch("/api/v1/keys/generate", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ organization: org, contact_email: email }),
        }).then(r => r.json());
        const out = document.getElementById("generated-key-output");
        if (out && res.api_key) {
            out.innerHTML = `✅ Issued M2M Key for <b>${res.organization}</b>: <code>${res.api_key}</code>`;
        }
    });

    bootstrap();
});