from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.airfarex.index_engine import load_methodology_pack
from src.airfarex.ingestion import (
    DEFAULT_UPSTREAM_API_URL,
    fetch_upstream_api,
    load_all_sqlite_shards,
    load_raw_json,
    merge_raw_records,
    normalize_raw_records,
)
from src.airfarex.quality import (
    build_item_day_df,
    clean_and_audit_observations,
    merge_quality_reports,
)
from src.airfarex.store import (
    DASHBOARD_BUNDLE_PATH,
    LOCAL_PARQUET_PATH,
    STORE,
    build_dashboard_bundle,
    download_r2_artifacts,
    read_clean_parquet,
    upload_r2_artifacts,
    write_clean_parquet,
)


RAW_JSON_PATH = PROJECT_ROOT / "data" / "raw" / "airfare_index.json"
DEFAULT_SQLITE_DIR = PROJECT_ROOT.parent / "SIH26"
IST = timezone(timedelta(hours=5, minutes=30))

DEDUP_COLS = [
    "collection_timestamp",
    "source",
    "route",
    "advance_days",
    "airline",
    "flight_number",
    "departure_time",
    "total_fare",
]


def _recent_ist_dates(days_back: int) -> list[str]:
    today_ist = datetime.now(IST).date()
    count = max(int(days_back), 1)
    return [
        (today_ist - timedelta(days=offset)).isoformat()
        for offset in range(count - 1, -1, -1)
    ]


def _load_local_bundle(bundle_path: Path) -> dict[str, Any] | None:
    if not bundle_path.exists():
        return None
    try:
        with bundle_path.open("r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def main() -> None:
    parser = argparse.ArgumentParser(description="AirFareX Unified & Incremental R2 Pipeline")
    parser.add_argument("--source", choices=["api", "sqlite", "local_json"], default="sqlite")
    parser.add_argument("--api-url", default=os.getenv("UPSTREAM_API_URL", DEFAULT_UPSTREAM_API_URL))
    parser.add_argument("--sqlite-path", default=str(DEFAULT_SQLITE_DIR), help="Path to SIH26 folder or single .db file")
    parser.add_argument("--hours-back", type=int, default=720, help="Rolling lookback hours (ignored if --days-back is set)")
    parser.add_argument("--days-back", type=int, default=None, help="Exact IST calendar days to fetch from API (e.g. 2 = yesterday + today)")
    parser.add_argument("--sync-r2", action="store_true", help="Download existing Parquet + bundle from Cloudflare R2 before merging")
    parser.add_argument("--save-raw-json", action="store_true", help="Also write consolidated raw JSON archive")
    parser.add_argument("--upload-r2", action="store_true", help="Upload Parquet + RAM bundle to Cloudflare R2")
    args = parser.parse_args()

    print("=" * 72)
    print("AIRFAREX UNIFIED PIPELINE (INCREMENTAL R2 -> ZSTD PARQUET)")
    print("=" * 72)

    methodology = load_methodology_pack(PROJECT_ROOT / "config" / "methodology.yaml")
    allowed_routes = set(methodology["route_weights"].keys())

    hist_clean_df = pd.DataFrame()
    old_bundle: dict[str, Any] | None = None
    replaced_dates: set[Any] = set()

    if args.sync_r2:
        print("[0/5] Syncing existing historical artifacts from Cloudflare R2...")
        pq_ok, bundle_ok = download_r2_artifacts(LOCAL_PARQUET_PATH, DASHBOARD_BUNDLE_PATH)
        if pq_ok:
            hist_clean_df = read_clean_parquet(LOCAL_PARQUET_PATH)
            if not hist_clean_df.empty:
                print(
                    f"      Loaded R2 history: {len(hist_clean_df):,} clean rows "
                    f"({hist_clean_df['collection_date'].min()} -> {hist_clean_df['collection_date'].max()})"
                )
        else:
            print("      No existing Parquet in R2 yet (starting fresh).")

        if bundle_ok:
            old_bundle = _load_local_bundle(DASHBOARD_BUNDLE_PATH)
            print("      Loaded existing dashboard_bundle.json from R2.")
        else:
            print("      No existing dashboard_bundle.json in R2 yet.")
    else:
        old_bundle = _load_local_bundle(DASHBOARD_BUNDLE_PATH)

    if args.source == "api" and args.days_back is not None:
        target_dates = _recent_ist_dates(args.days_back)
        print(f"[1/5] Incremental API fetch for IST calendar dates: {', '.join(target_dates)}")

        new_clean_frames: list[pd.DataFrame] = []
        daily_reports: dict[str, dict[str, Any]] = {}
        raw_archive_batch: list[dict[str, Any]] = []

        for d_str in target_dates:
            incoming_day = fetch_upstream_api(api_url=args.api_url, target_date=d_str)
            print(f"      -> {d_str}: fetched {len(incoming_day):,} raw rows from API")
            if not incoming_day:
                continue

            if args.save_raw_json:
                raw_archive_batch.extend(incoming_day)

            day_norm_df = normalize_raw_records(incoming_day)
            day_clean_df, _, day_report = clean_and_audit_observations(
                day_norm_df,
                methodology=methodology,
                allowed_routes=allowed_routes,
            )
            print(
                f"         cleaned {day_report['final_clean_rows']:,} nonstop rows "
                f"({day_report['retention_rate_pct']}%)"
            )
            daily_reports[d_str] = day_report

            if not day_clean_df.empty:
                new_clean_frames.append(day_clean_df)
                replaced_dates.update(day_clean_df["collection_date"].dropna().unique().tolist())

        if args.save_raw_json and raw_archive_batch:
            RAW_JSON_PATH.parent.mkdir(parents=True, exist_ok=True)
            tmp_raw = RAW_JSON_PATH.with_suffix(".tmp.json")
            with tmp_raw.open("w", encoding="utf-8") as f:
                json.dump({"raw_fares": raw_archive_batch}, f, separators=(",", ":"))
            tmp_raw.replace(RAW_JSON_PATH)

        print("[2/5] Merging cleaned calendar days with R2 historical Parquet...")
        if not hist_clean_df.empty and replaced_dates:
            kept_hist = hist_clean_df[~hist_clean_df["collection_date"].isin(replaced_dates)].copy()
        else:
            kept_hist = hist_clean_df.copy()

        frames_to_concat = [df for df in [kept_hist, *new_clean_frames] if not df.empty]
        if not frames_to_concat:
            raise RuntimeError("No historical or incoming airfare observations available to process.")

        clean_df = pd.concat(frames_to_concat, ignore_index=True)
        present_dedup = [c for c in DEDUP_COLS if c in clean_df.columns]
        if present_dedup:
            clean_df = clean_df.drop_duplicates(subset=present_dedup, keep="first").reset_index(drop=True)

        print("[3/5] Rebuilding item-day panel & cumulative hygiene report...")
        item_day_df = build_item_day_df(clean_df)
        prev_quality = old_bundle.get("quality_report") if old_bundle else None
        prev_max_date = old_bundle.get("metadata", {}).get("max_date") if old_bundle else None
        quality_report = merge_quality_reports(
            previous_report=prev_quality,
            previous_max_date=prev_max_date,
            daily_reports=daily_reports,
            merged_clean_df=clean_df,
            item_day_df=item_day_df,
        )
        print(
            f"      Total clean nonstop rows: {quality_report['final_clean_rows']:,} "
            f"({quality_report['retention_rate_pct']}%) | Item-day rows: {quality_report['item_day_rows']:,}"
        )
    else:
        existing_raw = load_raw_json(RAW_JSON_PATH)
        print(f"[1/5] Existing raw JSON cache: {len(existing_raw):,} rows")

        if args.source == "api":
            incoming = fetch_upstream_api(api_url=args.api_url, hours_back=args.hours_back)
            raw_records, added = merge_raw_records(existing_raw, incoming)
            print(f"      Fetched {len(incoming):,} from API | Added {added:,} new unique records")
        elif args.source == "sqlite":
            print(f"      Scanning '*airfare_index.db' shards in: {args.sqlite_path}")
            incoming = load_all_sqlite_shards(args.sqlite_path)
            raw_records, added = merge_raw_records(existing_raw, incoming)
            print(f"      Total deduplicated raw rows across all shards: {len(raw_records):,}")
        else:
            raw_records = existing_raw

        if not raw_records:
            raise RuntimeError("No raw airfare records found to process.")

        if args.save_raw_json:
            RAW_JSON_PATH.parent.mkdir(parents=True, exist_ok=True)
            tmp_raw = RAW_JSON_PATH.with_suffix(".tmp.json")
            with tmp_raw.open("w", encoding="utf-8") as f:
                json.dump({"raw_fares": raw_records}, f, separators=(",", ":"))
            tmp_raw.replace(RAW_JSON_PATH)
            print(f"      Saved raw JSON archive to {RAW_JSON_PATH}")

        print(f"[2/5] Normalizing {len(raw_records):,} raw rows in memory...")
        norm_df = normalize_raw_records(raw_records)

        print("[3/5] Running hygiene audit & item-day consolidation...")
        clean_df, item_day_df, quality_report = clean_and_audit_observations(
            norm_df,
            methodology=methodology,
            allowed_routes=allowed_routes,
        )
        print(
            f"      Clean nonstop rows: {quality_report['final_clean_rows']:,} "
            f"({quality_report['retention_rate_pct']}%) | Item-day rows: {quality_report['item_day_rows']:,}"
        )

    print("[4/5] Writing ZSTD Parquet & pre-computed RAM dashboard bundle...")
    pq_path = write_clean_parquet(clean_df, LOCAL_PARQUET_PATH)
    pq_mb = pq_path.stat().st_size / (1024 * 1024)

    existing_pub = None
    if old_bundle and old_bundle.get("daily_series"):
        try:
            existing_pub = pd.DataFrame(old_bundle["daily_series"])
            if replaced_dates and "collection_date" in existing_pub.columns:
                replaced_iso = {str(d) for d in replaced_dates}
                existing_pub = existing_pub[
                    ~existing_pub["collection_date"].astype(str).isin(replaced_iso)
                ].reset_index(drop=True)
                if existing_pub.empty:
                    existing_pub = None
        except Exception:
            existing_pub = None

    bundle = build_dashboard_bundle(
        clean_df=clean_df,
        item_day_df=item_day_df,
        quality_report=quality_report,
        methodology=methodology,
        existing_published_df=existing_pub,
        output_path=DASHBOARD_BUNDLE_PATH,
    )
    bundle_kb = DASHBOARD_BUNDLE_PATH.stat().st_size / 1024
    print(f"      Parquet size: {pq_mb:.2f} MB | Dashboard bundle size: {bundle_kb:.1f} KB")
    print(
        f"      Date range: {bundle['metadata']['min_date']} -> {bundle['metadata']['max_date']} | "
        f"Latest APIx-21: {bundle['kpis']['apix_21']} | Status: {bundle['kpis']['publication_status']}"
    )

    if args.upload_r2:
        print("[5/5] Uploading lean artifacts to Cloudflare R2...")
        upload_r2_artifacts(pq_path, DASHBOARD_BUNDLE_PATH)
        print("      Uploaded clean_observations.parquet and dashboard_bundle.json to R2.")
    else:
        print("[5/5] Skipping R2 upload (pass --upload-r2 to sync).")

    STORE.invalidate()
    print("=" * 72)
    print("PIPELINE COMPLETE")
    print("=" * 72)


if __name__ == "__main__":
    main()