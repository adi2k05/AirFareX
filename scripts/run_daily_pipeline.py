from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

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
from src.airfarex.quality import clean_and_audit_observations
from src.airfarex.store import (
    DASHBOARD_BUNDLE_PATH,
    LOCAL_PARQUET_PATH,
    R2_BUCKET,
    R2_BUNDLE_KEY,
    R2_PARQUET_KEY,
    STORE,
    _r2_client,
    build_dashboard_bundle,
    write_clean_parquet,
)


RAW_JSON_PATH = PROJECT_ROOT / "data" / "raw" / "airfare_index.json"
DEFAULT_SQLITE_DIR = PROJECT_ROOT.parent / "SIH26"


def main() -> None:
    parser = argparse.ArgumentParser(description="AirFareX Unified Multi-Shard Pipeline")
    parser.add_argument("--source", choices=["api", "sqlite", "local_json"], default="sqlite")
    parser.add_argument("--api-url", default=os.getenv("UPSTREAM_API_URL", DEFAULT_UPSTREAM_API_URL))
    parser.add_argument("--sqlite-path", default=str(DEFAULT_SQLITE_DIR), help="Path to SIH26 folder or single .db file")
    parser.add_argument("--hours-back", type=int, default=720)
    parser.add_argument("--save-raw-json", action="store_true", help="Also write consolidated raw JSON archive")
    parser.add_argument("--upload-r2", action="store_true", help="Upload Parquet + RAM bundle to Cloudflare R2")
    args = parser.parse_args()

    print("=" * 72)
    print("AIRFAREX UNIFIED PIPELINE (*airfare_index.db -> ZSTD PARQUET)")
    print("=" * 72)

    methodology = load_methodology_pack(PROJECT_ROOT / "config" / "methodology.yaml")
    allowed_routes = set(methodology["route_weights"].keys())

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
    if DASHBOARD_BUNDLE_PATH.exists():
        try:
            old_bundle = STORE.get_bundle()
            if old_bundle.get("daily_series"):
                existing_pub = pd.DataFrame(old_bundle["daily_series"])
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
        client = _r2_client()
        if client is None:
            raise RuntimeError("R2 credentials missing in environment.")
        client.upload_file(str(pq_path), R2_BUCKET, R2_PARQUET_KEY)
        client.upload_file(str(DASHBOARD_BUNDLE_PATH), R2_BUCKET, R2_BUNDLE_KEY)
        print("      Uploaded clean_observations.parquet and dashboard_bundle.json to R2.")
    else:
        print("[5/5] Skipping R2 upload (pass --upload-r2 to sync).")

    STORE.invalidate()
    print("=" * 72)
    print("PIPELINE COMPLETE")
    print("=" * 72)


if __name__ == "__main__":
    main()
