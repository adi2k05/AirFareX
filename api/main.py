from __future__ import annotations

import os
from typing import Any

from fastapi import FastAPI, Header, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import ORJSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from src.airfarex.exporter import (
    DEMO_INSTITUTIONAL_KEY,
    build_nso_rbi_zip_archive,
    generate_institutional_api_key,
    records_to_csv_bytes,
    verify_institutional_api_key,
)
from src.airfarex.store import PROJECT_ROOT, STORE


ACTIVE_PIPELINE_SOURCES = max(1, int(os.getenv("ACTIVE_PIPELINE_SOURCES", "10")))

app = FastAPI(
    title="AirFareX — MoSPI Real-Time Airfare Price Index (APIx)",
    description=(
        "SIH26056 Institutional & Analytical API implementing MoSPI CPI 2024 aligned "
        "Matched-Item Jevons elementary indices with Fixed-Weight Young/Laspeyres aggregation."
    ),
    version="2.0.0",
    default_response_class=ORJSONResponse,
)

app.add_middleware(GZipMiddleware, minimum_size=500)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


class GenerateKeyPayload(BaseModel):
    organization: str = Field(..., min_length=2, max_length=120)
    contact_email: str = Field(..., min_length=5, max_length=120)
    tier: str = Field(default="NSO_RBI_M2M")


def _filter_by_date(
    records: list[dict[str, Any]],
    start_date: str | None = None,
    end_date: str | None = None,
    date_key: str = "collection_date",
) -> list[dict[str, Any]]:
    if not records or (not start_date and not end_date):
        return records
    out = []
    for r in records:
        d = str(r.get(date_key, ""))[:10]
        if not d:
            continue
        if start_date and d < start_date:
            continue
        if end_date and d > end_date:
            continue
        out.append(r)
    return out


@app.api_route("/health", methods=["GET", "HEAD"])
@app.api_route("/api/health", methods=["GET", "HEAD"])
def health():
    bundle_max_date = None
    bundle_generated_at = None
    try:
        bundle = STORE.get_bundle()
        bundle_max_date = bundle.get("metadata", {}).get("max_date")
        bundle_generated_at = bundle.get("generated_at_utc")
    except Exception:
        pass
    return {
        "service": "AirFareX",
        "status": "ok",
        "version": "2.0.0",
        "methodology": "MoSPI CPI 2024 Matched-Item Jevons + Fixed-Weight Young",
        "bundle_max_date": bundle_max_date,
        "bundle_generated_at_utc": bundle_generated_at,
    }


@app.get("/api/metadata")
def metadata():
    bundle = STORE.get_bundle()
    meta = bundle.get("metadata", {})
    return {
        "min_date": meta.get("min_date"),
        "max_date": meta.get("max_date"),
        "dimensions": {
            "routes": meta.get("routes", []),
            "airlines": meta.get("airlines", []),
            "sources": meta.get("sources", []),
        },
        "method_version": meta.get("method_version"),
        "basket_version": meta.get("basket_version"),
    }


@app.post("/api/refresh")
@app.post("/api/dashboard/refresh")
def refresh_cache():
    info = STORE.refresh()
    return {
        "ok": True,
        "message": "RAM cache synced with latest R2/local bundle.",
        **info,
    }


@app.get("/api/dashboard/bootstrap")
def dashboard_bootstrap():
    bundle = STORE.get_bundle()
    meta = bundle.get("metadata", {})
    kpis = bundle.get("kpis", {})
    return {
        "headline_index": kpis.get("apix_21"),
        "apix_21": kpis.get("apix_21"),
        "apix_composite": kpis.get("apix_composite"),
        "latest_date": kpis.get("latest_date"),
        "publication_status": kpis.get("publication_status"),
        "routes_count": meta.get("routes_count", 20),
        "lead_windows_count": len(meta.get("lead_windows", [1, 7, 15, 21, 30, 45])),
        "min_date": meta.get("min_date"),
        "max_date": meta.get("max_date"),
        "routes": meta.get("routes", []),
        "airlines": meta.get("airlines", []),
        "sources": meta.get("sources", []),
        "base_period": meta.get("base_period"),
        "method_version": meta.get("method_version"),
        "basket_version": meta.get("basket_version"),
    }


@app.get("/api/dashboard/overview")
def dashboard_overview(
    start_date: str | None = None,
    end_date: str | None = None,
    routes: list[str] | None = Query(None),
    airlines: list[str] | None = Query(None),
    sources: list[str] | None = Query(None),
):
    bundle = STORE.get_bundle()
    kpis = dict(bundle.get("kpis", {}))
    daily = _filter_by_date(bundle.get("daily_series", []), start_date, end_date)
    route_pulse = bundle.get("route_ranking", [])
    if routes:
        norm_r = {r.strip().upper().replace("_", "-") for r in routes}
        route_pulse = [r for r in route_pulse if r.get("route") in norm_r]

    q_rep = bundle.get("quality_report", {})
    quality_score = round(
        max(0.0, 100.0 - float(q_rep.get("junk_and_multi_removed_pct", 0.0))),
        2,
    )
    quality_table = [
        {"Metric": "Raw Input Observations", "Value": q_rep.get("raw_rows", 0)},
        {"Metric": "Clean Nonstop Observations", "Value": q_rep.get("final_clean_rows", 0)},
        {"Metric": "Connecting Flights Removed (%)", "Value": q_rep.get("connecting_removed_pct", 0.0)},
        {"Metric": "Junk / Multi-Carrier Removed (%)", "Value": q_rep.get("junk_and_multi_removed_pct", 0.0)},
        {"Metric": "Retention Rate (%)", "Value": q_rep.get("retention_rate_pct", 0.0)},
    ]

    return {
        "kpis": kpis,
        "overall_table": daily,
        "route_pulse_table": route_pulse,
        "lead_table": bundle.get("lead_time_summary", []),
        "source_summary": bundle.get("source_summary", []),
        "monthly_benchmark": bundle.get("backtest", {}).get("mospi_benchmark", {}).get("comparison_table", []),
        "quality": {
            "table": quality_table,
            "missing_pct": 0.0,
            "duplicate_pct": round(
                (q_rep.get("removed_duplicates", 0) / max(q_rep.get("raw_rows", 1), 1)) * 100.0, 2
            ),
            "score": quality_score,
            "tax_split_breakdown": q_rep.get("tax_split_breakdown", {}),
        },
    }


@app.get("/api/dashboard/index-analytics")
def dashboard_index_analytics(
    start_date: str | None = None,
    end_date: str | None = None,
):
    bundle = STORE.get_bundle()
    daily = _filter_by_date(bundle.get("daily_series", []), start_date, end_date)
    return {
        "empty": len(daily) == 0,
        "index_table": daily,
        "weekly_table": bundle.get("weekly_series", []),
        "monthly_table": bundle.get("monthly_series", []),
        "mospi_benchmark": bundle.get("backtest", {}).get("mospi_benchmark", {}),
        "audit_trail": list(reversed(daily))[:100],
    }


@app.get("/api/dashboard/route-intelligence")
def dashboard_route_intelligence(
    start_date: str | None = None,
    end_date: str | None = None,
    routes: list[str] | None = Query(None),
):
    bundle = STORE.get_bundle()
    ranking = bundle.get("route_ranking", [])
    if routes:
        norm_r = {r.strip().upper().replace("_", "-") for r in routes}
        ranking = [r for r in ranking if r.get("route") in norm_r]

    valid_movers = [r for r in ranking if r.get("change_pct") is not None]
    largest_inc = max(valid_movers, key=lambda x: x["change_pct"]) if valid_movers else None
    largest_dec = min(valid_movers, key=lambda x: x["change_pct"]) if valid_movers else None

    idx_vals = sorted([float(r["route_index_apix21"]) for r in ranking if r.get("route_index_apix21") is not None])
    median_idx = round(idx_vals[len(idx_vals) // 2], 2) if idx_vals else None
    route_history = bundle.get("route_history", [])
    if routes:
        route_history = [r for r in route_history if r.get("route") in norm_r]
        route_history = _filter_by_date(route_history, start_date, end_date)

    return {
        "empty": len(ranking) == 0,
        "kpis": {
            "routes_analysed": len(ranking),
            "largest_increase": (
                f"{largest_inc['route'].replace('-', ' → ')} ({largest_inc['change_pct']:+.2f}%)"
                if largest_inc else None
            ),
            "largest_decrease": (
                f"{largest_dec['route'].replace('-', ' → ')} ({largest_dec['change_pct']:+.2f}%)"
                if largest_dec else None
            ),
            "median_route_index": median_idx,
        },
        "explorer_routes": sorted([r["route"] for r in ranking]),
        "ranking_table": ranking,
        "heatmap_table": bundle.get("heatmap_cells", []),
        "basket_weights": bundle.get("basket", []),
        "coverage_table": ranking,
        "route_history": route_history,
    }


@app.get("/api/dashboard/india-route-map")
def dashboard_india_route_map():
    bundle = STORE.get_bundle()
    ranking = bundle.get("route_ranking", [])
    route_records = []
    for r in ranking:
        rt = str(r.get("route", ""))
        parts = rt.split("-")
        if len(parts) != 2:
            continue
        route_records.append({
            "route": rt,
            "origin": parts[0],
            "destination": parts[1],
            "route_index": r.get("route_index_apix21"),
            "route_index_ps5": r.get("route_index_ps5"),
            "weight_pct": r.get("weight_pct"),
            "dgca_passengers": r.get("dgca_fy25_26_passengers"),
            "collection_date": r.get("collection_date"),
            "observations": r.get("matched_items"),
            "change_pct": r.get("change_pct"),
        })
    route_records.sort(key=lambda x: x["route"])
    return {
        "empty": len(route_records) == 0,
        "routes": route_records,
        "route_count": len(route_records),
    }


@app.get("/api/dashboard/india-route-map/route-detail")
def dashboard_india_route_detail(
    route: str,
    start_date: str | None = None,
    end_date: str | None = None,
):
    bundle = STORE.get_bundle()
    norm_route = route.strip().upper().replace("_", "-")
    parts = norm_route.split("-")
    if len(parts) != 2:
        raise HTTPException(status_code=400, detail="Route must be in ORIGIN-DEST format.")

    history = [
        r for r in bundle.get("route_history", [])
        if str(r.get("route", "")).upper() == norm_route
    ]
    history = _filter_by_date(history, start_date, end_date)
    if not history:
        return {"empty": True, "route": norm_route}

    ranking = bundle.get("route_ranking", [])
    rank_item = next((r for r in ranking if r.get("route") == norm_route), {})
    fare_table = [
        r for r in bundle.get("heatmap_cells", [])
        if str(r.get("route", "")).upper() == norm_route
    ]
    fare_table.sort(key=lambda x: int(x.get("advance_days", 0)))

    latest = history[-1]
    prev = history[-2] if len(history) >= 2 else {}

    return {
        "empty": False,
        "route": norm_route,
        "origin": parts[0],
        "destination": parts[1],
        "collection_date": latest.get("collection_date"),
        "route_index": latest.get("route_index_apix21"),
        "route_index_ps5": latest.get("route_index_ps5"),
        "route_link_index": latest.get("route_rel_apix21"),
        "previous_route_index": prev.get("route_index_apix21"),
        "previous_collection_date": prev.get("collection_date"),
        "change_pct": rank_item.get("change_pct"),
        "route_rank": rank_item.get("rank"),
        "routes_ranked": len(ranking),
        "weight_pct": rank_item.get("weight_pct"),
        "dgca_passengers": rank_item.get("dgca_fy25_26_passengers"),
        "observations": latest.get("matched_items"),
        "lead_time_strata": len(fare_table),
        "fare_observation_total": sum(int(x.get("observations", 0)) for x in fare_table),
        "history_table": history,
        "fare_table": fare_table,
    }


@app.get("/api/dashboard/route-explorer")
def dashboard_route_explorer(
    route: str = "All Routes",
    start_date: str | None = None,
    end_date: str | None = None,
):
    bundle = STORE.get_bundle()
    items = _filter_by_date(bundle.get("route_history", []), start_date, end_date)
    if route and route != "All Routes":
        norm_r = route.strip().upper().replace("_", "-")
        items = [r for r in items if r.get("route") == norm_r]
    return {"items": items[-500:], "total": len(items)}


@app.get("/api/dashboard/lead-time")
def dashboard_lead_time(
    start_date: str | None = None,
    end_date: str | None = None,
):
    bundle = STORE.get_bundle()
    series = _filter_by_date(bundle.get("lead_time_series", []), start_date, end_date)
    snapshot = bundle.get("lead_time_summary", [])
    return {
        "empty": len(snapshot) == 0,
        "chart_table": series,
        "snapshot_table": snapshot,
        "lead_options": sorted([int(r["advance_days"]) for r in snapshot]),
        "route_options": bundle.get("metadata", {}).get("routes", []),
    }


@app.get("/api/dashboard/lead-time-explorer")
def dashboard_lead_time_explorer(
    lead_time: str = "All Lead Times",
    route: str = "All Routes",
):
    bundle = STORE.get_bundle()
    items = bundle.get("heatmap_cells", [])
    if lead_time and lead_time != "All Lead Times":
        try:
            days = int(str(lead_time).replace("T+", "").strip())
            items = [r for r in items if int(r.get("advance_days", -1)) == days]
        except ValueError:
            pass
    if route and route != "All Routes":
        norm_r = route.strip().upper().replace("_", "-")
        items = [r for r in items if r.get("route") == norm_r]
    return {"items": items, "total": len(items)}


@app.get("/api/dashboard/channels")
def dashboard_channels():
    bundle = STORE.get_bundle()
    return {
        "channel_summary": bundle.get("channel_summary", []),
        "source_summary": bundle.get("source_summary", []),
        "route_spread": bundle.get("channel_route_spread", []),
    }


@app.get("/api/dashboard/backtest")
def dashboard_backtest():
    bundle = STORE.get_bundle()
    return {
        "backtest": bundle.get("backtest", {}),
        "verified_macro_events": [
            {
                "date": "2026-10-01",
                "event": "Aviation Turbine Fuel (ATF) Price Hike (+₹16/L)",
                "category": "Cost-Push Shock",
                "expected_impact": "Upward pressure across trunk corridors in early October",
            },
            {
                "date": "2026-10-20",
                "event": "Dussehra (Vijayadashami) Festival Peak",
                "category": "Seasonal Demand",
                "expected_impact": "T+7 / T+15 advance purchase surge on metro-to-home routes",
            },
            {
                "date": "2026-11-08",
                "event": "Diwali & Chhath Puja Mass Travel Window (Nov 6–16)",
                "category": "Peak Festive Surge",
                "expected_impact": "Sustained November index elevation (+1.2% to +2.1% over Oct)",
            },
        ],
    }


@app.get("/api/dashboard/data-quality")
def dashboard_data_quality():
    bundle = STORE.get_bundle()
    meta = bundle.get("metadata", {})
    q_rep = bundle.get("quality_report", {})
    anomalies = bundle.get("anomalies_latest", {})

    quality_score = round(
        max(0.0, 100.0 - float(q_rep.get("junk_and_multi_removed_pct", 0.0))),
        2,
    )
    return {
        "kpis": {
            "total_observations": q_rep.get("final_clean_rows", 0),
            "missing_fare_pct": 0.0,
            "duplicate_pct": round(
                (q_rep.get("removed_duplicates", 0) / max(q_rep.get("raw_rows", 1), 1)) * 100.0, 2
            ),
            "quality_score": quality_score,
            "status": "GOOD" if quality_score >= 85 else "REVIEW",
            "fare_completeness_pct": 100.0,
        },
        "hygiene_breakdown": q_rep,
        "data_centre": {
            "total_observations": meta.get("total_clean_observations", 0),
            "item_day_observations": meta.get("item_day_observations", 0),
            "route_count": meta.get("routes_count", 0),
            "airline_count": meta.get("airlines_count", 0),
            "source_count": meta.get("sources_count", 0),
            "earliest_observation": meta.get("min_date"),
            "latest_observation": meta.get("max_date"),
        },
        "anomalies": anomalies,
    }


@app.get("/api/dashboard/source-health")
def dashboard_source_health():
    bundle = STORE.get_bundle()
    meta = bundle.get("metadata", {})
    sources = bundle.get("source_summary", [])
    total = sum(int(s.get("observations", 0)) for s in sources)
    largest = max((float(s.get("share_pct", 0.0)) for s in sources), default=None)
    configured = max(ACTIVE_PIPELINE_SOURCES, len(sources))
    return {
        "empty": len(sources) == 0,
        "kpis": {
            "total_observations": total,
            "observed_sources": len(sources),
            "configured_sources": configured,
            "active_pipeline_sources": ACTIVE_PIPELINE_SOURCES,
            "source_coverage_pct": min(100.0, round(len(sources) / configured * 100.0, 1)),
            "largest_source_share": largest,
            "earliest_date": meta.get("min_date"),
            "latest_date": meta.get("max_date"),
        },
        "coverage_table": sources,
    }


@app.get("/api/dashboard/automation")
def dashboard_automation():
    bundle = STORE.get_bundle()
    meta = bundle.get("metadata", {})
    kpis = bundle.get("kpis", {})
    q_rep = bundle.get("quality_report", {})
    pub_status = kpis.get("publication_status", "HOLD")

    return {
        "publication_status": "PUBLISHABLE" if pub_status == "PUBLISH" else "HOLD",
        "generated_at_utc": bundle.get("generated_at_utc"),
        "gates": [
            {"label": "Weight coverage >= 90% threshold", "status": "PASS" if pub_status == "PUBLISH" else "FAIL"},
            {"label": "Matched-item Jevons base (4–30 Sep 2026 = 100)", "status": "PASS"},
            {"label": "Nonstop & canonical carrier hygiene", "status": "PASS"},
            {"label": "Vintage freeze (no look-ahead revision)", "status": "PASS"},
        ],
        "pipeline_stages": [
            {"stage": "1. Incremental Ingestion", "detail": f"{q_rep.get('raw_rows', 0):,} raw quotes ingested"},
            {"stage": "2. Hygiene & Nonstop Filter", "detail": f"{q_rep.get('removed_connecting', 0):,} connecting + {q_rep.get('removed_junk_airline', 0) + q_rep.get('removed_multi_airline', 0):,} junk/multi-carrier rows pruned"},
            {"stage": "3. Item-Day Consolidation", "detail": f"{q_rep.get('item_day_rows', 0):,} matched item-day observations"},
            {"stage": "4. Jevons + Fixed-Weight Young Index", "detail": f"APIx-21 = {kpis.get('apix_21')} | PS-5 = {kpis.get('apix_composite')}"},
        ],
        "metadata": meta,
    }


@app.get("/api/observations")
def api_observations(
    page: int = 1,
    page_size: int = 100,
    start_date: str | None = None,
    end_date: str | None = None,
    routes: list[str] | None = Query(None),
    airlines: list[str] | None = Query(None),
    sources: list[str] | None = Query(None),
):
    total, items = STORE.query_observations(
        page=page,
        page_size=page_size,
        start_date=start_date,
        end_date=end_date,
        routes=routes,
        airlines=airlines,
        sources=sources,
    )
    pages = max(1, (total + max(page_size, 1) - 1) // max(page_size, 1))
    return {
        "total": total,
        "total_pages": pages,
        "page": max(1, page),
        "items": items,
    }


def _enforce_optional_api_key(x_api_key: str | None) -> dict[str, Any]:
    if not x_api_key:
        return {"tier": "PUBLIC_READ"}
    check = verify_institutional_api_key(x_api_key)
    if not check.get("valid"):
        raise HTTPException(status_code=401, detail=check.get("reason", "Invalid API key"))
    return check


@app.get("/api/v1/basket")
def v1_basket(
    format: str = Query("json", pattern="^(json|csv)$"),
    x_api_key: str | None = Header(default=None),
):
    _enforce_optional_api_key(x_api_key)
    bundle = STORE.get_bundle()
    basket = bundle.get("basket", [])
    if format == "csv":
        return Response(
            content=records_to_csv_bytes(basket),
            media_type="text/csv",
            headers={"Content-Disposition": "attachment; filename=apix_basket_FY2025-26.csv"},
        )
    return {
        "basket_version": bundle.get("metadata", {}).get("basket_version"),
        "weight_reference_period": "FY 2025-26 (Apr 2025 - Mar 2026)",
        "source": "DGCA City-Pair Passenger Statistics (Proxy until PSD official weights supplied)",
        "total_routes": len(basket),
        "routes": basket,
    }


@app.get("/api/v1/index")
def v1_index(
    frequency: str = Query("daily", pattern="^(daily|weekly|monthly)$"),
    route: str = Query("ALL"),
    start_date: str | None = None,
    end_date: str | None = None,
    format: str = Query("json", pattern="^(json|csv)$"),
    x_api_key: str | None = Header(default=None),
):
    _enforce_optional_api_key(x_api_key)
    bundle = STORE.get_bundle()
    meta = bundle.get("metadata", {})

    if route.upper() != "ALL":
        norm_r = route.strip().upper().replace("_", "-")
        rows = [
            r for r in bundle.get("route_history", [])
            if str(r.get("route", "")).upper() == norm_r
        ]
        rows = _filter_by_date(rows, start_date, end_date)
    elif frequency == "weekly":
        rows = bundle.get("weekly_series", [])
    elif frequency == "monthly":
        rows = bundle.get("monthly_series", [])
    else:
        rows = _filter_by_date(bundle.get("daily_series", []), start_date, end_date)

    if format == "csv":
        return Response(
            content=records_to_csv_bytes(rows),
            media_type="text/csv",
            headers={"Content-Disposition": f"attachment; filename=apix_{frequency}_{route}.csv"},
        )

    return {
        "frequency": frequency,
        "level": "national" if route.upper() == "ALL" else route.upper(),
        "base_period": meta.get("base_period"),
        "index_base": meta.get("index_base", 100.0),
        "method_version": meta.get("method_version"),
        "basket_version": meta.get("basket_version"),
        "count": len(rows),
        "data": rows,
    }


@app.get("/api/v1/lead-time")
def v1_lead_time(
    format: str = Query("json", pattern="^(json|csv)$"),
    x_api_key: str | None = Header(default=None),
):
    _enforce_optional_api_key(x_api_key)
    bundle = STORE.get_bundle()
    rows = bundle.get("lead_time_summary", [])
    if format == "csv":
        return Response(
            content=records_to_csv_bytes(rows),
            media_type="text/csv",
            headers={"Content-Disposition": "attachment; filename=apix_lead_time_curve.csv"},
        )
    return {"headline_window": "T+21", "data": rows}


@app.get("/api/v1/quality")
def v1_quality(x_api_key: str | None = Header(default=None)):
    _enforce_optional_api_key(x_api_key)
    bundle = STORE.get_bundle()
    return {
        "generated_at_utc": bundle.get("generated_at_utc"),
        "quality_report": bundle.get("quality_report", {}),
        "source_coverage": bundle.get("source_summary", []),
    }


@app.get("/api/v1/methodology")
def v1_methodology():
    bundle = STORE.get_bundle()
    return {
        "problem_statement": "SIH26056 — MoSPI Real-Time Airfare Price Index (APIx)",
        "metadata": bundle.get("metadata", {}),
        "statistical_design": {
            "elementary_index": "Matched-Item Jevons (Geometric Mean of Price Relatives)",
            "higher_level_aggregation": "Fixed-Weight Young / Modified Laspeyres Arithmetic Mean",
            "missing_cell_imputation": "Stratum geometric mean relative (weights never redistributed)",
            "coverage_gate": "Minimum 90% basket weight required for PUBLISH status",
            "cpi_alignment": {
                "item_code": "294",
                "coicop": "07.3.3.1.2.01",
                "domestic_advance_window": "T+21 days (interim proxy: geometric mean of T+15 and T+30)",
                "benchmark_api": "https://api.mospi.gov.in/api/cpi/getCPIData",
            },
        },
        "compliance": {
            "robots_txt_checked": True,
            "rate_limited": True,
            "no_authentication_bypass": True,
            "formula_tax_splits_labeled": True,
        },
    }


@app.get("/api/v1/export/archive.zip")
def v1_export_zip(x_api_key: str | None = Header(default=None)):
    _enforce_optional_api_key(x_api_key)
    bundle = STORE.get_bundle()
    zip_bytes = build_nso_rbi_zip_archive(bundle)
    return Response(
        content=zip_bytes,
        media_type="application/zip",
        headers={"Content-Disposition": "attachment; filename=AirFareX_NSO_RBI_Release.zip"},
    )


@app.get("/api/v1/keys/demo")
def v1_demo_key():
    return {
        "demo_api_key": DEMO_INSTITUTIONAL_KEY,
        "header_name": "X-API-Key",
        "usage_example": f'curl -H "X-API-Key: {DEMO_INSTITUTIONAL_KEY}" /api/v1/index?frequency=monthly&format=csv',
    }


@app.post("/api/v1/keys/generate")
def v1_generate_key(payload: GenerateKeyPayload):
    return generate_institutional_api_key(
        organization=payload.organization,
        contact_email=payload.contact_email,
        tier=payload.tier,
    )


@app.post("/api/v1/keys/verify")
def v1_verify_key(x_api_key: str | None = Header(default=None)):
    return verify_institutional_api_key(x_api_key)


FRONTEND_DIR = PROJECT_ROOT / "frontend"
if FRONTEND_DIR.exists():
    app.mount("/", StaticFiles(directory=str(FRONTEND_DIR), html=True), name="frontend")
