from __future__ import annotations

import json
import os
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from threading import RLock
from typing import Any, Sequence

import duckdb
import numpy as np
import pandas as pd

from src.airfarex.backtest import (
    compute_bootstrap_confidence_band,
    run_full_backtest_suite,
)
from src.airfarex.index_engine import compute_apix


PROJECT_ROOT = Path(__file__).resolve().parents[2]
PROCESSED_DIR = PROJECT_ROOT / "data" / "processed"
REPORTS_DIR = PROJECT_ROOT / "data" / "reports"

LOCAL_PARQUET_PATH = PROCESSED_DIR / "clean_observations.parquet"
DASHBOARD_BUNDLE_PATH = PROCESSED_DIR / "dashboard_bundle.json"
BACKTEST_REPORT_PATH = REPORTS_DIR / "backtest_report.json"

R2_BUCKET = os.getenv("R2_BUCKET", "airfare-data").strip()
R2_ACCOUNT_ID = os.getenv("R2_ACCOUNT_ID", "").strip()
R2_ACCESS_KEY_ID = os.getenv("R2_ACCESS_KEY_ID", "").strip()
R2_SECRET_ACCESS_KEY = os.getenv("R2_SECRET_ACCESS_KEY", "").strip()
R2_ENDPOINT_URL = os.getenv(
    "R2_ENDPOINT_URL",
    f"https://{R2_ACCOUNT_ID}.r2.cloudflarestorage.com" if R2_ACCOUNT_ID else "",
).strip()

R2_PARQUET_KEY = "processed/clean_observations.parquet"
R2_BUNDLE_KEY = "processed/dashboard_bundle.json"
R2_SYNC_TTL_SECONDS = int(os.getenv("R2_SYNC_TTL_SECONDS", "300"))
DUCKDB_MEMORY_LIMIT = os.getenv("DUCKDB_MEMORY_LIMIT", "160MB").strip()
DUCKDB_THREADS = max(1, int(os.getenv("DUCKDB_THREADS", "2")))

DIRECT_AIRLINE_SOURCES = {
    "IndiGo Direct",
    "Air India Direct",
    "Air India Express Direct",
    "Akasa Direct",
    "SpiceJet Direct",
    "indigo",
    "air_india",
    "air_india_express",
    "akasa",
    "spicejet",
}


def _r2_config() -> tuple[str, str, str, str, str]:
    bucket = (os.getenv("R2_BUCKET") or R2_BUCKET).strip()
    account_id = (os.getenv("R2_ACCOUNT_ID") or R2_ACCOUNT_ID).strip()
    access_key = (os.getenv("R2_ACCESS_KEY_ID") or R2_ACCESS_KEY_ID).strip()
    secret_key = (os.getenv("R2_SECRET_ACCESS_KEY") or R2_SECRET_ACCESS_KEY).strip()
    endpoint = (os.getenv("R2_ENDPOINT_URL") or R2_ENDPOINT_URL).strip()
    if not endpoint and account_id:
        endpoint = f"https://{account_id}.r2.cloudflarestorage.com"
    return bucket, account_id, access_key, secret_key, endpoint


def _r2_client():
    bucket, _, access_key, secret_key, endpoint = _r2_config()
    if not all([bucket, access_key, secret_key, endpoint]):
        return None
    import boto3

    return boto3.client(
        "s3",
        endpoint_url=endpoint,
        aws_access_key_id=access_key,
        aws_secret_access_key=secret_key,
        region_name="auto",
    )


def _is_r2_not_found(exc: Exception) -> bool:
    resp = getattr(exc, "response", None)
    if not isinstance(resp, dict):
        return False
    code = str(resp.get("Error", {}).get("Code", ""))
    status = str(resp.get("ResponseMetadata", {}).get("HTTPStatusCode", ""))
    return code in {"404", "NoSuchKey", "NotFound"} or status == "404"


def _download_r2_atomic(client: Any, bucket: str, key: str, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = dest.with_name(f"{dest.name}.r2tmp")
    try:
        client.download_file(bucket, key, str(tmp_path))
        tmp_path.replace(dest)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def download_r2_artifacts(
    parquet_path: Path = LOCAL_PARQUET_PATH,
    bundle_path: Path = DASHBOARD_BUNDLE_PATH,
) -> tuple[bool, bool]:
    client = _r2_client()
    bucket = _r2_config()[0]
    if client is None:
        raise RuntimeError("R2 credentials missing in environment.")

    parquet_ok = False
    bundle_ok = False

    try:
        _download_r2_atomic(client, bucket, R2_PARQUET_KEY, parquet_path)
        parquet_ok = True
    except Exception as exc:
        if not _is_r2_not_found(exc):
            raise

    try:
        _download_r2_atomic(client, bucket, R2_BUNDLE_KEY, bundle_path)
        bundle_ok = True
    except Exception as exc:
        if not _is_r2_not_found(exc):
            raise

    return parquet_ok, bundle_ok


def upload_r2_artifacts(
    parquet_path: Path = LOCAL_PARQUET_PATH,
    bundle_path: Path = DASHBOARD_BUNDLE_PATH,
) -> None:
    client = _r2_client()
    bucket = _r2_config()[0]
    if client is None:
        raise RuntimeError("R2 credentials missing in environment.")
    client.upload_file(
        str(parquet_path),
        bucket,
        R2_PARQUET_KEY,
        ExtraArgs={"ContentType": "application/octet-stream", "CacheControl": "no-cache"},
    )
    client.upload_file(
        str(bundle_path),
        bucket,
        R2_BUNDLE_KEY,
        ExtraArgs={"ContentType": "application/json", "CacheControl": "no-cache"},
    )


def read_clean_parquet(parquet_path: Path = LOCAL_PARQUET_PATH) -> pd.DataFrame:
    if not parquet_path.exists():
        return pd.DataFrame()

    df = pd.read_parquet(parquet_path)
    if df.empty:
        return df

    if "collection_timestamp" in df.columns:
        df["collection_timestamp"] = pd.to_datetime(df["collection_timestamp"], errors="coerce")
    if "collection_date" in df.columns:
        df["collection_date"] = pd.to_datetime(df["collection_date"], errors="coerce").dt.date
    if "travel_date" in df.columns:
        df["travel_date"] = pd.to_datetime(df["travel_date"], errors="coerce").dt.date

    str_cols = (
        "source", "route", "origin", "destination", "airline",
        "flight_number", "departure_time", "arrival_time",
        "fare_class", "availability", "fare_split_method", "item_id",
    )
    for col in str_cols:
        if col in df.columns:
            df[col] = df[col].fillna("").astype(str)

    for col in ("base_fare", "taxes", "fees", "total_fare"):
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce")

    if "advance_days" in df.columns:
        df["advance_days"] = pd.to_numeric(df["advance_days"], errors="coerce")
    if "stops" in df.columns:
        df["stops"] = pd.to_numeric(df["stops"], errors="coerce").fillna(0).astype(int)

    return df


def _sync_r2_cached_file(
    key: str,
    cached_path: Path,
    known_etag: str | None,
    force_check: bool = False,
) -> tuple[Path, str | None, bool]:
    """
    Checks R2 ETag via lightweight HEAD request and atomically downloads ONLY when
    the file is missing or R2 has a newer version. Falls back to existing local cache
    on transient network errors so the live dashboard never goes down.
    """
    client = _r2_client()
    bucket = _r2_config()[0]
    if client is None:
        if cached_path.exists():
            return cached_path, known_etag, False
        raise FileNotFoundError(f"{cached_path.name} not found locally and R2 credentials are not set.")

    if not cached_path.exists():
        _download_r2_atomic(client, bucket, key, cached_path)
        etag = None
        try:
            etag = str(client.head_object(Bucket=bucket, Key=key).get("ETag") or "")
        except Exception:
            pass
        return cached_path, etag, True

    if not force_check and known_etag is not None:
        return cached_path, known_etag, False

    try:
        head = client.head_object(Bucket=bucket, Key=key)
        remote_etag = str(head.get("ETag") or "")
        if not known_etag or (remote_etag and remote_etag != known_etag):
            _download_r2_atomic(client, bucket, key, cached_path)
            return cached_path, remote_etag, True
        return cached_path, remote_etag, False
    except Exception:
        return cached_path, known_etag, False


def resolve_parquet_path(force_r2_check: bool = False) -> Path:
    prefer_r2 = os.getenv("RENDER", "").lower() == "true"
    if LOCAL_PARQUET_PATH.exists() and not prefer_r2:
        return LOCAL_PARQUET_PATH

    cache_dir = Path(tempfile.gettempdir()) / "airfarex"
    cached_path = cache_dir / "clean_observations.parquet"
    if _r2_client() is None:
        if LOCAL_PARQUET_PATH.exists():
            return LOCAL_PARQUET_PATH
        raise FileNotFoundError(
            f"Clean Parquet not found at {LOCAL_PARQUET_PATH} and R2 credentials are not set."
        )

    path, _, _ = _sync_r2_cached_file(
        key=R2_PARQUET_KEY,
        cached_path=cached_path,
        known_etag=None if force_r2_check else "",
        force_check=force_r2_check,
    )
    return path


def write_clean_parquet(clean_df: pd.DataFrame, output_path: Path = LOCAL_PARQUET_PATH) -> Path:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    out = clean_df.copy()

    for col in ("source", "route", "origin", "destination", "airline", "fare_class", "availability", "fare_split_method"):
        if col in out.columns:
            out[col] = out[col].astype("string")

    if "advance_days" in out.columns:
        out["advance_days"] = pd.to_numeric(out["advance_days"], errors="coerce").astype("Int16")

    if "stops" in out.columns:
        out["stops"] = pd.to_numeric(out["stops"], errors="coerce").fillna(0).astype("Int8")

    out = out.sort_values(["collection_date", "route", "advance_days"]).reset_index(drop=True)

    temp_path = output_path.with_suffix(".tmp.parquet")
    out.to_parquet(
        temp_path,
        engine="pyarrow",
        compression="zstd",
        compression_level=6,
        row_group_size=100_000,
        index=False,
    )
    temp_path.replace(output_path)
    return output_path


def _df_to_clean_records(df: pd.DataFrame, limit: int | None = None) -> list[dict[str, Any]]:
    if df is None or df.empty:
        return []
    sub = df.head(limit).copy() if limit else df.copy()
    sub = sub.astype(object).where(pd.notna(sub), None)
    records = sub.to_dict(orient="records")
    for r in records:
        for k, v in r.items():
            if hasattr(v, "isoformat"):
                r[k] = v.isoformat()
    return records


def build_dashboard_bundle(
    clean_df: pd.DataFrame,
    item_day_df: pd.DataFrame,
    quality_report: dict[str, Any],
    methodology: dict[str, Any],
    existing_published_df: pd.DataFrame | None = None,
    output_path: Path = DASHBOARD_BUNDLE_PATH,
) -> dict[str, Any]:
    apix_out = compute_apix(
        item_day_df=item_day_df,
        methodology=methodology,
        existing_published_df=existing_published_df,
    )
    daily_df = apix_out["daily"]
    weekly_df = apix_out["weekly"]
    monthly_df = apix_out["monthly"]
    routes_df = apix_out["routes"]
    cells_df = apix_out["cells"]
    idx_meta = apix_out["metadata"]

    backtest_res = run_full_backtest_suite(item_day_df, methodology)
    ci_df = compute_bootstrap_confidence_band(routes_df, methodology["route_weights"])
    if not daily_df.empty and not ci_df.empty:
        ci_cols = [
            c for c in daily_df.columns
            if c.startswith(("ci_lower_95", "ci_upper_95"))
        ]
        if ci_cols:
            daily_df = daily_df.drop(columns=ci_cols)
        daily_df = daily_df.merge(ci_df, on="collection_date", how="left")

    pub_daily = daily_df[daily_df["status"] == "PUBLISH"].copy() if not daily_df.empty else pd.DataFrame()
    latest_row = pub_daily.iloc[-1] if not pub_daily.empty else None
    prev_row = pub_daily.iloc[-2] if len(pub_daily) >= 2 else None

    current_apix21 = float(latest_row["apix_21"]) if latest_row is not None and pd.notna(latest_row["apix_21"]) else None
    current_comp = float(latest_row["apix_composite"]) if latest_row is not None and pd.notna(latest_row["apix_composite"]) else None
    prev_apix21 = float(prev_row["apix_21"]) if prev_row is not None and pd.notna(prev_row["apix_21"]) else None
    prev_comp = float(prev_row["apix_composite"]) if prev_row is not None and pd.notna(prev_row["apix_composite"]) else None

    change_1d = round(((current_apix21 - prev_apix21) / prev_apix21) * 100.0, 2) if (current_apix21 and prev_apix21) else None
    change_7d = None
    if len(pub_daily) >= 8 and current_apix21:
        val_7d = float(pub_daily.iloc[-8]["apix_21"])
        if val_7d > 0:
            change_7d = round(((current_apix21 - val_7d) / val_7d) * 100.0, 2)
    change_30d = None
    if len(pub_daily) >= 31 and current_apix21:
        val_30d = float(pub_daily.iloc[-31]["apix_21"])
        if val_30d > 0:
            change_30d = round(((current_apix21 - val_30d) / val_30d) * 100.0, 2)

    routes_list = sorted(clean_df["route"].dropna().unique().tolist()) if not clean_df.empty else []
    airlines_list = sorted(clean_df["airline"].dropna().unique().tolist()) if not clean_df.empty else []
    sources_list = sorted(clean_df["source"].dropna().unique().tolist()) if not clean_df.empty else []
    min_date = str(clean_df["collection_date"].min()) if not clean_df.empty else None
    max_date = str(clean_df["collection_date"].max()) if not clean_df.empty else None

    source_summary_records: list[dict[str, Any]] = []
    channel_summary_records: list[dict[str, Any]] = []
    channel_route_spread: list[dict[str, Any]] = []

    if not clean_df.empty:
        total_obs = len(clean_df)
        src_grp = (
            clean_df.groupby("source", as_index=False)
            .agg(
                observations=("total_fare", "count"),
                median_fare=("total_fare", "median"),
                mean_fare=("total_fare", "mean"),
                routes_covered=("route", "nunique"),
                active_days=("collection_date", "nunique"),
            )
            .sort_values("observations", ascending=False)
        )
        src_grp["share_pct"] = (src_grp["observations"] / total_obs * 100.0).round(2)
        src_grp["median_fare"] = src_grp["median_fare"].round(2)
        src_grp["mean_fare"] = src_grp["mean_fare"].round(2)
        src_grp["channel_type"] = src_grp["source"].map(
            lambda s: "Airline Direct" if s in DIRECT_AIRLINE_SOURCES else "OTA Aggregator"
        )
        source_summary_records = _df_to_clean_records(src_grp)

        work_ch = clean_df[["route", "advance_days", "source", "total_fare"]].copy()
        work_ch["channel_type"] = np.where(
            work_ch["source"].isin(DIRECT_AIRLINE_SOURCES),
            "Airline Direct",
            "OTA Aggregator",
        )
        ch_grp = (
            work_ch.groupby("channel_type", as_index=False)
            .agg(
                observations=("total_fare", "count"),
                median_fare=("total_fare", "median"),
                mean_fare=("total_fare", "mean"),
                p25_fare=("total_fare", lambda s: float(np.percentile(s, 25))),
                p75_fare=("total_fare", lambda s: float(np.percentile(s, 75))),
            )
        )
        ch_grp["share_pct"] = (ch_grp["observations"] / total_obs * 100.0).round(2)
        for col in ("median_fare", "mean_fare", "p25_fare", "p75_fare"):
            ch_grp[col] = ch_grp[col].round(2)
        channel_summary_records = _df_to_clean_records(ch_grp)

        rt_ch = (
            work_ch.groupby(["route", "channel_type"], as_index=False)["total_fare"]
            .median()
            .pivot(index="route", columns="channel_type", values="total_fare")
            .reset_index()
        )
        if "Airline Direct" in rt_ch.columns and "OTA Aggregator" in rt_ch.columns:
            rt_ch["spread_inr"] = (rt_ch["OTA Aggregator"] - rt_ch["Airline Direct"]).round(2)
            rt_ch["spread_pct"] = (
                (rt_ch["OTA Aggregator"] - rt_ch["Airline Direct"]) / rt_ch["Airline Direct"] * 100.0
            ).round(2)
            rt_ch["Airline Direct"] = rt_ch["Airline Direct"].round(2)
            rt_ch["OTA Aggregator"] = rt_ch["OTA Aggregator"].round(2)
            channel_route_spread = _df_to_clean_records(rt_ch.sort_values("route"))

    basket_df = methodology["basket_df"].copy()
    route_ranking_records: list[dict[str, Any]] = []
    if not routes_df.empty:
        ordered_rt = routes_df.sort_values(["route", "collection_date"]).copy()
        latest_rt = ordered_rt.groupby("route", as_index=False).tail(1).copy()

        movers_map: dict[str, float] = {}
        prev_idx_map: dict[str, float] = {}
        prev_date_map: dict[str, str] = {}
        for rt_code, grp in ordered_rt.groupby("route"):
            valid_h = grp[grp["route_index_apix21"].notna()]
            if len(valid_h) >= 2:
                prev_v = float(valid_h.iloc[-2]["route_index_apix21"])
                curr_v = float(valid_h.iloc[-1]["route_index_apix21"])
                prev_idx_map[str(rt_code)] = round(prev_v, 2)
                prev_date_map[str(rt_code)] = str(valid_h.iloc[-2]["collection_date"])
                if prev_v > 0:
                    movers_map[str(rt_code)] = round(((curr_v - prev_v) / prev_v) * 100.0, 2)

        latest_rt["previous_route_index"] = latest_rt["route"].map(prev_idx_map)
        latest_rt["previous_collection_date"] = latest_rt["route"].map(prev_date_map)
        latest_rt["change_pct"] = latest_rt["route"].map(movers_map)
        latest_rt["route_index_apix21"] = latest_rt["route_index_apix21"].round(2)
        latest_rt["route_index_ps5"] = latest_rt["route_index_ps5"].round(2)
        latest_rt["weight_pct"] = (latest_rt["weight"] * 100.0).round(2)

        if "passengers" in basket_df.columns:
            pax_map = dict(zip(basket_df["route"], basket_df["passengers"]))
            latest_rt["dgca_fy25_26_passengers"] = latest_rt["route"].map(pax_map)

        latest_rt = latest_rt.sort_values("route_index_apix21", ascending=False).reset_index(drop=True)
        latest_rt["rank"] = latest_rt.index + 1
        route_ranking_records = _df_to_clean_records(latest_rt)

    heatmap_records: list[dict[str, Any]] = []
    lead_time_summary_records: list[dict[str, Any]] = []
    if not clean_df.empty:
        rt_lead = (
            clean_df.groupby(["route", "advance_days"], as_index=False)
            .agg(
                observations=("total_fare", "count"),
                median_fare=("total_fare", "median"),
                mean_fare=("total_fare", "mean"),
            )
        )
        rt_lead["median_fare"] = rt_lead["median_fare"].round(2)
        rt_lead["mean_fare"] = rt_lead["mean_fare"].round(2)
        heatmap_records = _df_to_clean_records(rt_lead)

        lt_sum = (
            clean_df.groupby("advance_days", as_index=False)
            .agg(
                observations=("total_fare", "count"),
                median_fare=("total_fare", "median"),
                mean_fare=("total_fare", "mean"),
                min_fare=("total_fare", "min"),
                max_fare=("total_fare", "max"),
            )
            .sort_values("advance_days")
        )
        for col in ("median_fare", "mean_fare", "min_fare", "max_fare"):
            lt_sum[col] = lt_sum[col].round(2)
        lead_time_summary_records = _df_to_clean_records(lt_sum)

    lead_time_index_records: list[dict[str, Any]] = []
    if not cells_df.empty:
        c_work = cells_df.copy()
        c_work["w"] = c_work["route"].map(methodology["route_weights"])
        c_work = c_work[c_work["cell_relative"].notna() & c_work["w"].notna()]
        c_work["w_rel"] = c_work["cell_relative"] * c_work["w"]
        lt_idx = (
            c_work.groupby(["collection_date", "advance_days"], as_index=False)
            .agg(
                w_sum=("w", "sum"),
                w_rel_sum=("w_rel", "sum"),
                matched_items=("matched_items", "sum"),
            )
        )
        lt_idx["airfare_index"] = (lt_idx["w_rel_sum"] / lt_idx["w_sum"]).round(2)
        lead_time_index_records = _df_to_clean_records(
            lt_idx[["collection_date", "advance_days", "airfare_index", "matched_items"]].sort_values(
                ["collection_date", "advance_days"]
            )
        )

    anomaly_records: list[dict[str, Any]] = []
    latest_reviewed_count = 0
    if not clean_df.empty and max_date:
        latest_day_df = clean_df[clean_df["collection_date"].astype(str) == max_date].copy()
        latest_reviewed_count = len(latest_day_df)
        if not latest_day_df.empty:
            q1 = latest_day_df.groupby("route")["total_fare"].transform(lambda s: np.percentile(s, 25))
            q3 = latest_day_df.groupby("route")["total_fare"].transform(lambda s: np.percentile(s, 75))
            iqr = q3 - q1
            flagged = latest_day_df[
                (latest_day_df["total_fare"] < (q1 - 1.5 * iqr))
                | (latest_day_df["total_fare"] > (q3 + 1.5 * iqr))
            ][["collection_timestamp", "route", "airline", "source", "advance_days", "total_fare"]].head(250)
            anomaly_records = _df_to_clean_records(flagged)

    route_history_records = _df_to_clean_records(
        routes_df[[
            "collection_date", "route", "route_index_apix21", "route_index_ps5",
            "route_rel_apix21", "matched_items", "imputed_cells", "weight",
        ]].round({"route_index_apix21": 2, "route_index_ps5": 2, "route_rel_apix21": 2})
    ) if not routes_df.empty else []

    bundle: dict[str, Any] = {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "metadata": {
            **idx_meta,
            "min_date": min_date,
            "max_date": max_date,
            "total_clean_observations": int(len(clean_df)),
            "item_day_observations": int(len(item_day_df)),
            "routes_count": len(routes_list),
            "airlines_count": len(airlines_list),
            "sources_count": len(sources_list),
            "lead_windows": sorted(methodology["lead_time"]["monitored_windows"]),
            "routes": routes_list,
            "airlines": airlines_list,
            "sources": sources_list,
        },
        "kpis": {
            "current_index": round(current_apix21, 2) if current_apix21 is not None else None,
            "apix_21": round(current_apix21, 2) if current_apix21 is not None else None,
            "apix_composite": round(current_comp, 2) if current_comp is not None else None,
            "previous_index": round(prev_apix21, 2) if prev_apix21 is not None else None,
            "previous_composite": round(prev_comp, 2) if prev_comp is not None else None,
            "period_change": change_1d,
            "change_7d": change_7d,
            "change_30d": change_30d,
            "latest_date": str(latest_row["collection_date"]) if latest_row is not None else max_date,
            "publication_status": str(latest_row["status"]) if latest_row is not None else "HOLD",
            "total_observations": int(len(clean_df)),
            "total_routes": len(routes_list),
            "retention_rate_percent": quality_report.get("retention_rate_pct", 0.0),
            "airline_count": len(airlines_list),
            "source_count": len(sources_list),
        },
        "basket": _df_to_clean_records(basket_df),
        "daily_series": _df_to_clean_records(daily_df),
        "weekly_series": _df_to_clean_records(weekly_df),
        "monthly_series": _df_to_clean_records(monthly_df),
        "route_ranking": route_ranking_records,
        "route_history": route_history_records,
        "heatmap_cells": heatmap_records,
        "lead_time_summary": lead_time_summary_records,
        "lead_time_series": lead_time_index_records,
        "source_summary": source_summary_records,
        "channel_summary": channel_summary_records,
        "channel_route_spread": channel_route_spread,
        "quality_report": quality_report,
        "anomalies_latest": {
            "selected_date": max_date,
            "reviewed": latest_reviewed_count,
            "count": len(anomaly_records),
            "rate": round((len(anomaly_records) / latest_reviewed_count * 100.0) if latest_reviewed_count else 0.0, 2),
            "flagged": anomaly_records,
        },
        "backtest": backtest_res,
    }

    output_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_json = output_path.with_suffix(".tmp.json")
    with tmp_json.open("w", encoding="utf-8") as f:
        json.dump(bundle, f, separators=(",", ":"), default=str)
    tmp_json.replace(output_path)

    BACKTEST_REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp_bt = BACKTEST_REPORT_PATH.with_suffix(".tmp.json")
    with tmp_bt.open("w", encoding="utf-8") as f:
        json.dump(backtest_res, f, indent=2, default=str)
    tmp_bt.replace(BACKTEST_REPORT_PATH)

    return bundle


class FastRamStore:
    def __init__(self) -> None:
        self._lock = RLock()
        self._bundle_mtime: int | None = None
        self._bundle_cache: dict[str, Any] | None = None
        self._bundle_etag: str | None = None
        self._bundle_last_r2_check: float = 0.0

        self._duck_conn: duckdb.DuckDBPyConnection | None = None
        self._duck_parquet_sig: tuple[str, int, int] | None = None
        self._parquet_etag: str | None = None
        self._parquet_last_r2_check: float = 0.0

    def invalidate(self) -> None:
        with self._lock:
            self._bundle_mtime = None
            self._bundle_cache = None
            self._bundle_last_r2_check = 0.0
            self._parquet_last_r2_check = 0.0
            if self._duck_conn is not None:
                try:
                    self._duck_conn.close()
                except Exception:
                    pass
                self._duck_conn = None
                self._duck_parquet_sig = None

    def refresh(self) -> dict[str, Any]:
        """Forces an immediate R2 ETag check and reloads bundle into RAM."""
        with self._lock:
            self.invalidate()
            bundle = self.get_bundle(force_r2_check=True)
            meta = bundle.get("metadata", {})
            return {
                "max_date": meta.get("max_date"),
                "generated_at_utc": bundle.get("generated_at_utc"),
                "total_clean_observations": meta.get("total_clean_observations"),
            }

    def _resolve_bundle_path(self, force_r2_check: bool = False) -> Path:
        prefer_r2 = os.getenv("RENDER", "").lower() == "true"
        if DASHBOARD_BUNDLE_PATH.exists() and not prefer_r2:
            return DASHBOARD_BUNDLE_PATH

        client = _r2_client()
        if client is None:
            if DASHBOARD_BUNDLE_PATH.exists():
                return DASHBOARD_BUNDLE_PATH
            raise FileNotFoundError(
                f"Dashboard bundle not found at {DASHBOARD_BUNDLE_PATH} and R2 credentials are not set."
            )

        if prefer_r2:
            cache_dir = Path(tempfile.gettempdir()) / "airfarex"
            cached_path = cache_dir / "dashboard_bundle.json"
            now = time.monotonic()
            ttl_expired = (now - self._bundle_last_r2_check) >= R2_SYNC_TTL_SECONDS
            if force_r2_check or ttl_expired or not cached_path.exists():
                path, new_etag, updated = _sync_r2_cached_file(
                    key=R2_BUNDLE_KEY,
                    cached_path=cached_path,
                    known_etag=self._bundle_etag,
                    force_check=True,
                )
                self._bundle_etag = new_etag
                self._bundle_last_r2_check = now
                if updated:
                    self._bundle_cache = None
                    self._bundle_mtime = None
                return path
            return cached_path

        _download_r2_atomic(client, _r2_config()[0], R2_BUNDLE_KEY, DASHBOARD_BUNDLE_PATH)
        return DASHBOARD_BUNDLE_PATH

    def _resolve_parquet_cached(self, force_r2_check: bool = False) -> Path:
        prefer_r2 = os.getenv("RENDER", "").lower() == "true"
        if LOCAL_PARQUET_PATH.exists() and not prefer_r2:
            return LOCAL_PARQUET_PATH

        if _r2_client() is None:
            if LOCAL_PARQUET_PATH.exists():
                return LOCAL_PARQUET_PATH
            raise FileNotFoundError(
                f"Clean Parquet not found at {LOCAL_PARQUET_PATH} and R2 credentials are not set."
            )

        cache_dir = Path(tempfile.gettempdir()) / "airfarex"
        cached_path = cache_dir / "clean_observations.parquet"
        now = time.monotonic()
        ttl_expired = (now - self._parquet_last_r2_check) >= R2_SYNC_TTL_SECONDS
        if force_r2_check or ttl_expired or not cached_path.exists():
            path, new_etag, _ = _sync_r2_cached_file(
                key=R2_PARQUET_KEY,
                cached_path=cached_path,
                known_etag=self._parquet_etag,
                force_check=True,
            )
            self._parquet_etag = new_etag
            self._parquet_last_r2_check = now
            return path
        return cached_path

    def get_bundle(self, force_r2_check: bool = False) -> dict[str, Any]:
        with self._lock:
            bundle_path = self._resolve_bundle_path(force_r2_check=force_r2_check)
            mtime = bundle_path.stat().st_mtime_ns
            if self._bundle_cache is None or self._bundle_mtime != mtime:
                with bundle_path.open("r", encoding="utf-8") as f:
                    self._bundle_cache = json.load(f)
                self._bundle_mtime = mtime

            return self._bundle_cache

    def _get_duckdb(self) -> duckdb.DuckDBPyConnection:
        with self._lock:
            pq_path = self._resolve_parquet_cached()
            stat = pq_path.stat()
            sig = (str(pq_path), stat.st_mtime_ns, stat.st_size)

            if self._duck_conn is None or self._duck_parquet_sig != sig:
                if self._duck_conn is not None:
                    try:
                        self._duck_conn.close()
                    except Exception:
                        pass
                conn = duckdb.connect(database=":memory:")
                conn.execute(f"SET memory_limit='{DUCKDB_MEMORY_LIMIT}'")
                conn.execute(f"SET threads={DUCKDB_THREADS}")
                escaped = str(pq_path).replace("'", "''")
                conn.execute(
                    f"CREATE OR REPLACE VIEW observations AS SELECT * FROM read_parquet('{escaped}')"
                )
                self._duck_conn = conn
                self._duck_parquet_sig = sig
            return self._duck_conn

    def query_observations(
        self,
        page: int = 1,
        page_size: int = 100,
        start_date: str | None = None,
        end_date: str | None = None,
        routes: Sequence[str] | None = None,
        airlines: Sequence[str] | None = None,
        sources: Sequence[str] | None = None,
    ) -> tuple[int, list[dict[str, Any]]]:
        conn = self._get_duckdb()
        page = max(int(page), 1)
        page_size = min(max(int(page_size), 1), 1000)

        conditions: list[str] = []
        params: list[Any] = []

        if start_date:
            conditions.append("CAST(collection_date AS DATE) >= ?")
            params.append(start_date)
        if end_date:
            conditions.append("CAST(collection_date AS DATE) <= ?")
            params.append(end_date)
        if routes:
            norm_routes = [r.strip().upper().replace("_", "-") for r in routes if r]
            placeholders = ", ".join(["?"] * len(norm_routes))
            conditions.append(f"route IN ({placeholders})")
            params.extend(norm_routes)
        if airlines:
            placeholders = ", ".join(["?"] * len(airlines))
            conditions.append(f"airline IN ({placeholders})")
            params.extend(list(airlines))
        if sources:
            placeholders = ", ".join(["?"] * len(sources))
            conditions.append(f"source IN ({placeholders})")
            params.extend(list(sources))

        where_sql = ("WHERE " + " AND ".join(conditions)) if conditions else ""

        with self._lock:
            total = int(
                conn.execute(f"SELECT COUNT(*) FROM observations {where_sql}", params).fetchone()[0]
            )
            offset = (page - 1) * page_size
            df = conn.execute(
                f"""
                SELECT
                    collection_timestamp, collection_date, source, route,
                    airline, flight_number, departure_time, advance_days,
                    base_fare, taxes, fees, total_fare, fare_split_method
                FROM observations
                {where_sql}
                ORDER BY collection_timestamp DESC
                LIMIT ? OFFSET ?
                """,
                [*params, page_size, offset],
            ).fetchdf()

        return total, _df_to_clean_records(df)


STORE = FastRamStore()
