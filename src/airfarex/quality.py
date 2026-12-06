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
            "raw_rows": 0,
            "final_clean_rows": 0,
            "item_day_rows": 0,
            "retention_rate_pct": 0.0,
        }
        return df.copy(), df.copy(), empty_report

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
    item_day_df = item_day_df.drop(columns=["mean_log_fare"])
    work = work.drop(columns=["_log_fare"])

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
