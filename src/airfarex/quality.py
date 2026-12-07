from __future__ import annotations

import re
from typing import Any

import numpy as np
import pandas as pd


DEFAULT_CANONICAL_AIRLINES: dict[str, str] = {
    "indigo": "IndiGo",
    "6e": "IndiGo",
    "air india": "Air India",
    "airindia": "Air India",
    "ai": "Air India",
    "air india express": "Air India Express",
    "air-india express": "Air India Express",
    "airindia express": "Air India Express",
    "ix": "Air India Express",
    "akasa air": "Akasa Air",
    "akasaair": "Akasa Air",
    "akasa": "Akasa Air",
    "qp": "Akasa Air",
    "spicejet": "SpiceJet",
    "spice jet": "SpiceJet",
    "sg": "SpiceJet",
    "alliance air": "Alliance Air",
    "9i": "Alliance Air",
    "star air": "Star Air",
    "s5": "Star Air",
    "fly91": "Fly91",
    "ic": "Fly91",
}

DEFAULT_JUNK_TOKENS = ("VIEW FARES", "PARTNER", "UNKNOWN", "N/A", "NULL", "NONE")
DEFAULT_EXCLUDED_AIRPORTS = {"HDO", "NMI", "GOX"}

AUDIT_COUNT_KEYS = (
    "raw_rows",
    "removed_structural",
    "removed_alternate_airports",
    "sold_out_or_cancelled_count",
    "removed_invalid_fares",
    "removed_multi_airline",
    "removed_junk_airline",
    "removed_connecting",
    "removed_duplicates",
    "removed_outliers",
)


def _normalize_airline_series(
    airlines: pd.Series,
    canonical_map: dict[str, str],
    junk_tokens: tuple[str, ...],
) -> tuple[pd.Series, pd.Series, pd.Series]:
    raw = airlines.fillna("").astype(str).str.strip()
    upper = raw.str.upper()

    is_multi = raw.str.contains(r"[,/+&|]", regex=True)
    junk_pattern = "|".join(re.escape(tok) for tok in junk_tokens)
    is_junk = (raw == "") | upper.str.contains(junk_pattern, regex=True)

    lookup_key = (
        raw.str.lower()
        .str.replace(r"[-_]+", " ", regex=True)
        .str.replace(r"\s+", " ", regex=True)
        .str.strip()
    )
    normalized_map = {
        re.sub(r"\s+", " ", k.lower().replace("-", " ").replace("_", " ")).strip(): v
        for k, v in canonical_map.items()
    }
    mapped = lookup_key.map(normalized_map).fillna(raw)
    return mapped, is_multi, is_junk


def build_item_day_df(clean_df: pd.DataFrame) -> pd.DataFrame:
    if clean_df is None or clean_df.empty:
        return pd.DataFrame(columns=[
            "collection_date", "item_id", "route", "origin", "destination",
            "advance_days", "airline", "flight_number", "source",
            "scrape_count", "min_fare", "max_fare", "base_fare",
            "taxes", "fees", "item_price",
        ])

    work = clean_df.copy()
    work["collection_date"] = pd.to_datetime(work["collection_date"], errors="coerce").dt.date
    work["advance_days"] = pd.to_numeric(work["advance_days"], errors="coerce").astype(int)
    work["total_fare"] = pd.to_numeric(work["total_fare"], errors="coerce")
    work = work[work["collection_date"].notna() & work["total_fare"].notna() & (work["total_fare"] > 0)].copy()

    if work.empty:
        return pd.DataFrame(columns=[
            "collection_date", "item_id", "route", "origin", "destination",
            "advance_days", "airline", "flight_number", "source",
            "scrape_count", "min_fare", "max_fare", "base_fare",
            "taxes", "fees", "item_price",
        ])

    for col in ("route", "origin", "destination", "airline", "flight_number", "source"):
        if col in work.columns:
            work[col] = work[col].fillna("").astype(str)

    if "item_id" not in work.columns or work["item_id"].isna().any():
        work["item_id"] = (
            work["route"]
            + "|"
            + work["advance_days"].astype(str)
            + "|"
            + work["airline"]
            + "|"
            + work["flight_number"]
            + "|"
            + work["source"]
        )
    else:
        work["item_id"] = work["item_id"].astype(str)

    for col in ("base_fare", "taxes", "fees"):
        if col in work.columns:
            work[col] = pd.to_numeric(work[col], errors="coerce")
        else:
            work[col] = np.nan

    work["_log_fare"] = np.log(work["total_fare"])

    item_day_df = (
        work.groupby(
            ["collection_date", "item_id", "route", "origin", "destination", "advance_days", "airline", "flight_number", "source"],
            as_index=False,
        )
        .agg(
            scrape_count=("total_fare", "count"),
            mean_log_fare=("_log_fare", "mean"),
            min_fare=("total_fare", "min"),
            max_fare=("total_fare", "max"),
            base_fare=("base_fare", "mean"),
            taxes=("taxes", "mean"),
            fees=("fees", "mean"),
        )
    )
    item_day_df["item_price"] = np.exp(item_day_df["mean_log_fare"])
    return item_day_df.drop(columns=["mean_log_fare"])


def clean_and_audit_observations(
    df: pd.DataFrame,
    methodology: dict[str, Any] | None = None,
    allowed_routes: set[str] | None = None,
) -> tuple[pd.DataFrame, pd.DataFrame, dict[str, Any]]:
    cfg = methodology or {}
    clean_cfg = cfg.get("cleaning", {})
    idx_cfg = cfg.get("index_parameters", {})
    lead_cfg = cfg.get("lead_time", {})

    canonical_map = clean_cfg.get("canonical_airlines", DEFAULT_CANONICAL_AIRLINES)
    junk_tokens = tuple(clean_cfg.get("junk_airline_tokens", DEFAULT_JUNK_TOKENS))
    excluded_airports = set(clean_cfg.get("excluded_alternate_airports", DEFAULT_EXCLUDED_AIRPORTS))
    nonstop_only = bool(clean_cfg.get("nonstop_only", True))
    valid_windows = set(lead_cfg.get("monitored_windows", [1, 7, 15, 21, 30, 45]))
    lower_mult = float(idx_cfg.get("outlier_lower_mult", 0.20))
    upper_mult = float(idx_cfg.get("outlier_upper_mult", 5.00))

    raw_count = len(df)
    if df.empty:
        empty_report = {
            **{k: 0 for k in AUDIT_COUNT_KEYS},
            "final_clean_rows": 0,
            "item_day_rows": 0,
            "retention_rate_pct": 0.0,
            "connecting_removed_pct": 0.0,
            "junk_and_multi_removed_pct": 0.0,
            "tax_split_breakdown": {
                "scraped_rows": 0,
                "estimated_85_15_rows": 0,
                "scraped_share_pct": 0.0,
            },
        }
        return df.copy(), build_item_day_df(df), empty_report

    work = df.copy()

    valid_ts = work["collection_timestamp"].notna() & work["collection_date"].notna()
    valid_win = work["advance_days"].isin(valid_windows)
    valid_route_fmt = (
        work["origin"].notna()
        & work["destination"].notna()
        & (work["origin"] != "")
        & (work["destination"] != "")
        & (work["origin"] != work["destination"])
    )
    if allowed_routes:
        valid_route_fmt = valid_route_fmt & work["route"].isin(allowed_routes)

    removed_structural = int((~(valid_ts & valid_win & valid_route_fmt)).sum())
    work = work.loc[valid_ts & valid_win & valid_route_fmt].copy()

    alt_mask = work["origin"].isin(excluded_airports) | work["destination"].isin(excluded_airports)
    removed_alternate_airports = int(alt_mask.sum())
    work = work.loc[~alt_mask].copy()

    avail_lower = work["availability"].fillna("available").astype(str).str.lower()
    sold_out_mask = avail_lower.isin({"sold_out", "sold out", "cancelled", "unavailable"}) | work["total_fare"].isna()
    sold_out_count = int(sold_out_mask.sum())
    work = work.loc[~sold_out_mask].copy()

    pos_fare_mask = (work["total_fare"] > 0) & (work["base_fare"].isna() | (work["base_fare"] > 0))
    removed_invalid_fares = int((~pos_fare_mask).sum())
    work = work.loc[pos_fare_mask].copy()

    canon_airline, is_multi, is_junk = _normalize_airline_series(work["airline"], canonical_map, junk_tokens)
    work["airline"] = canon_airline
    removed_multi_airline = int(is_multi.sum())
    removed_junk_airline = int((~is_multi & is_junk).sum())
    work = work.loc[~(is_multi | is_junk)].copy()

    fn_clean = work["flight_number"].fillna("").astype(str).str.strip().str.upper()
    fn_connecting = fn_clean.str.contains(r"[|/,+]", regex=True)
    stops_connecting = work["stops"].notna() & (work["stops"] > 0)
    connecting_mask = fn_connecting | stops_connecting
    removed_connecting = int(connecting_mask.sum()) if nonstop_only else 0
    if nonstop_only:
        work = work.loc[~connecting_mask].copy()
        work["stops"] = 0

    fn_norm = (
        work["flight_number"]
        .fillna("")
        .astype(str)
        .str.strip()
        .str.upper()
        .str.replace(r"\s+", "-", regex=True)
    )
    missing_fn = (fn_norm == "") | (fn_norm == "NAN") | (fn_norm == "NONE")
    dep_fallback = "SLOT-" + work["departure_time"].fillna("TBD").astype(str).str.strip()
    work["flight_number"] = np.where(missing_fn, dep_fallback, fn_norm)

    has_taxes = work["taxes"].notna() & (work["taxes"] > 0)
    tax_ratio = np.where(has_taxes, work["taxes"] / work["total_fare"], np.nan)
    is_flat_15 = has_taxes & (np.abs(tax_ratio - 0.15) < 1e-4)
    explicit_method = work["fare_split_method"].fillna("").astype(str).str.strip()
    work["fare_split_method"] = np.where(
        explicit_method != "",
        explicit_method,
        np.where(is_flat_15, "estimated_85_15", np.where(has_taxes, "scraped", "unsplit_total_only")),
    )

    dedup_cols = [
        "collection_timestamp", "source", "route", "advance_days",
        "airline", "flight_number", "departure_time", "total_fare",
    ]
    before_dedup = len(work)
    work = work.drop_duplicates(subset=dedup_cols, keep="first").reset_index(drop=True)
    removed_duplicates = before_dedup - len(work)

    cell_median = work.groupby(["collection_date", "route", "advance_days"])["total_fare"].transform("median")
    in_bounds = (work["total_fare"] >= lower_mult * cell_median) & (work["total_fare"] <= upper_mult * cell_median)
    removed_outliers = int((~in_bounds).sum())
    work = work.loc[in_bounds].reset_index(drop=True)

    work["item_id"] = (
        work["route"]
        + "|"
        + work["advance_days"].astype(int).astype(str)
        + "|"
        + work["airline"]
        + "|"
        + work["flight_number"]
        + "|"
        + work["source"]
    )

    item_day_df = build_item_day_df(work)

    final_clean = len(work)
    scraped_tax_rows = int((work["fare_split_method"] == "scraped").sum())
    estimated_tax_rows = int((work["fare_split_method"] == "estimated_85_15").sum())

    quality_report: dict[str, Any] = {
        "raw_rows": raw_count,
        "removed_structural": removed_structural,
        "removed_alternate_airports": removed_alternate_airports,
        "sold_out_or_cancelled_count": sold_out_count,
        "removed_invalid_fares": removed_invalid_fares,
        "removed_multi_airline": removed_multi_airline,
        "removed_junk_airline": removed_junk_airline,
        "removed_connecting": removed_connecting,
        "removed_duplicates": removed_duplicates,
        "removed_outliers": removed_outliers,
        "final_clean_rows": final_clean,
        "item_day_rows": len(item_day_df),
        "retention_rate_pct": round((final_clean / raw_count * 100.0) if raw_count else 0.0, 2),
        "connecting_removed_pct": round((removed_connecting / raw_count * 100.0) if raw_count else 0.0, 2),
        "junk_and_multi_removed_pct": round(((removed_multi_airline + removed_junk_airline) / raw_count * 100.0) if raw_count else 0.0, 2),
        "tax_split_breakdown": {
            "scraped_rows": scraped_tax_rows,
            "estimated_85_15_rows": estimated_tax_rows,
            "scraped_share_pct": round((scraped_tax_rows / final_clean * 100.0) if final_clean else 0.0, 2),
        },
    }

    return work, item_day_df, quality_report


def merge_quality_reports(
    previous_report: dict[str, Any] | None,
    previous_max_date: str | None,
    daily_reports: dict[str, dict[str, Any]],
    merged_clean_df: pd.DataFrame,
    item_day_df: pd.DataFrame,
) -> dict[str, Any]:
    """
    Maintain cumulative Data Quality metrics across incremental calendar-day runs
    without double-counting dates that are re-fetched (e.g., yesterday's late catch-up).
    """
    prev = previous_report if isinstance(previous_report, dict) else {}
    daily_ledger: dict[str, dict[str, int]] = {}
    if isinstance(prev.get("daily_ledger"), dict):
        for dt_key, vals in prev["daily_ledger"].items():
            if isinstance(vals, dict):
                daily_ledger[str(dt_key)] = {k: int(vals.get(k, 0) or 0) for k in AUDIT_COUNT_KEYS}

    baseline: dict[str, int] | None = None
    baseline_through_date: str | None = prev.get("baseline_through_date")
    if isinstance(prev.get("baseline"), dict):
        baseline = {k: int(prev["baseline"].get(k, 0) or 0) for k in AUDIT_COUNT_KEYS}
    elif prev and int(prev.get("raw_rows", 0) or 0) > 0 and not daily_ledger:
        baseline = {k: int(prev.get(k, 0) or 0) for k in AUDIT_COUNT_KEYS}
        baseline_through_date = str(previous_max_date) if previous_max_date else None

    for dt_key, rep in daily_reports.items():
        daily_ledger[str(dt_key)] = {k: int(rep.get(k, 0) or 0) for k in AUDIT_COUNT_KEYS}

    totals = {k: int(baseline.get(k, 0)) if baseline else 0 for k in AUDIT_COUNT_KEYS}
    for dt_key, counts in sorted(daily_ledger.items()):
        if baseline is not None and baseline_through_date and dt_key <= baseline_through_date:
            continue
        for k in AUDIT_COUNT_KEYS:
            totals[k] += int(counts.get(k, 0))

    final_clean = int(len(merged_clean_df))
    raw_rows = max(totals["raw_rows"], final_clean)
    totals["raw_rows"] = raw_rows

    if not merged_clean_df.empty and "fare_split_method" in merged_clean_df.columns:
        methods = merged_clean_df["fare_split_method"].fillna("").astype(str)
        scraped_tax_rows = int((methods == "scraped").sum())
        estimated_tax_rows = int((methods == "estimated_85_15").sum())
    else:
        scraped_tax_rows = 0
        estimated_tax_rows = 0

    merged_report: dict[str, Any] = {
        **totals,
        "final_clean_rows": final_clean,
        "item_day_rows": int(len(item_day_df)),
        "retention_rate_pct": round((final_clean / raw_rows * 100.0) if raw_rows else 0.0, 2),
        "connecting_removed_pct": round((totals["removed_connecting"] / raw_rows * 100.0) if raw_rows else 0.0, 2),
        "junk_and_multi_removed_pct": round(
            ((totals["removed_multi_airline"] + totals["removed_junk_airline"]) / raw_rows * 100.0)
            if raw_rows else 0.0,
            2,
        ),
        "tax_split_breakdown": {
            "scraped_rows": scraped_tax_rows,
            "estimated_85_15_rows": estimated_tax_rows,
            "scraped_share_pct": round((scraped_tax_rows / final_clean * 100.0) if final_clean else 0.0, 2),
        },
        "daily_ledger": daily_ledger,
    }
    if baseline is not None:
        merged_report["baseline"] = baseline
        if baseline_through_date:
            merged_report["baseline_through_date"] = baseline_through_date

    return merged_report