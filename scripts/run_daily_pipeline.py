from __future__ import annotations

import argparse
import gzip
import json
import os
import shutil
import sys
import tempfile
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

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

SORT_COLS = [
    "collection_date",
    "route",
    "advance_days",
    "source",
    "airline",
    "flight_number",
    "collection_timestamp",
]


def _recent_ist_dates(days_back: int) -> list[str]:
    today_ist = datetime.now(IST).date()
    count = max(int(days_back), 1)
    return [
        (today_ist - timedelta(days=offset)).isoformat()
        for offset in range(count - 1, -1, -1)
    ]


def _parse_explicit_dates(dates_arg: str) -> list[str]:
    parsed: list[str] = []
    seen: set[str] = set()
    for token in dates_arg.split(","):
        cleaned = token.strip()
        if not cleaned:
            continue
        datetime.strptime(cleaned, "%Y-%m-%d")
        if cleaned not in seen:
            seen.add(cleaned)
            parsed.append(cleaned)
    if not parsed:
        raise ValueError("--dates must contain at least one YYYY-MM-DD date.")
    return sorted(parsed)


def _date_key_series(series: pd.Series) -> pd.Series:
    """Normalizes collection_date values (date, Timestamp, or ISO string) to YYYY-MM-DD."""
    return series.astype(str).str.slice(0, 10)


def _load_local_bundle(bundle_path: Path) -> dict[str, Any] | None:
    if not bundle_path.exists():
        return None
    try:
        with bundle_path.open("r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _wake_upstream_api(api_url: str, max_attempts: int = 4, timeout_s: int = 30) -> None:
    """Pings /health on the API host so Render free-tier cold starts never cause false empty fetches."""
    parts = urlsplit(api_url.strip())
    health_url = (
        f"{parts.scheme}://{parts.netloc}/health"
        if (parts.scheme and parts.netloc)
        else f"{api_url.rstrip('/')}/health"
    )
    for attempt in range(1, max_attempts + 1):
        try:
            req = urllib.request.Request(
                health_url,
                headers={"User-Agent": "AirFareX-Pipeline/2.0"},
            )
            with urllib.request.urlopen(req, timeout=timeout_s) as resp:
                if resp.status == 200:
                    if attempt > 1:
                        print(f"      Upstream API awake on attempt {attempt}/{max_attempts}.")
                    return
        except Exception as exc:
            wait_s = min(15 * attempt, 45)
            print(
                f"      [API Wakeup {attempt}/{max_attempts}] Waiting for {health_url} ({exc}); "
                f"retrying in {wait_s}s..."
            )
            if attempt < max_attempts:
                time.sleep(wait_s)


def _fetch_api_with_retry(
    api_url: str,
    target_date: str | None = None,
    hours_back: int | None = None,
    max_attempts: int = 3,
) -> list[dict[str, Any]]:
    last_exc: Exception | None = None
    for attempt in range(1, max_attempts + 1):
        try:
            if target_date is not None:
                return fetch_upstream_api(api_url=api_url, target_date=target_date)
            return fetch_upstream_api(api_url=api_url, hours_back=hours_back or 720)
        except Exception as exc:
            last_exc = exc
            if attempt < max_attempts:
                wait_s = 10 * attempt
                label = target_date or f"hours_back={hours_back}"
                print(
                    f"      [Retry {attempt}/{max_attempts}] API fetch failed for {label} ({exc}); "
                    f"retrying in {wait_s}s..."
                )
                time.sleep(wait_s)
    raise RuntimeError(f"Upstream API fetch failed after {max_attempts} attempts: {last_exc}") from last_exc


def _load_r2_cold_shards() -> list[dict[str, Any]]:
    """
    Optional historical rebuild helper: downloads SIH26 cold_shards/*airfare_index.db.gz
    from Cloudflare R2 into a temp directory and loads them via load_all_sqlite_shards().
    """
    bucket = (os.getenv("R2_BUCKET") or "").strip()
    account_id = (os.getenv("R2_ACCOUNT_ID") or "").strip()
    access_key = (os.getenv("R2_ACCESS_KEY_ID") or "").strip()
    secret_key = (os.getenv("R2_SECRET_ACCESS_KEY") or "").strip()
    endpoint = (os.getenv("R2_ENDPOINT_URL") or "").strip() or (
        f"https://{account_id}.r2.cloudflarestorage.com" if account_id else ""
    )
    if not all([bucket, access_key, secret_key, endpoint]):
        print("      [Cold Shards] R2 credentials incomplete; skipping R2 cold_shards/*.db.gz lookup.")
        return []

    try:
        import boto3
    except ImportError:
        print("      [Cold Shards] boto3 not installed; skipping R2 cold_shards/*.db.gz lookup.")
        return []

    client = boto3.client(
        "s3",
        endpoint_url=endpoint,
        aws_access_key_id=access_key,
        aws_secret_access_key=secret_key,
        region_name="auto",
    )

    keys: list[str] = []
    paginator = client.get_paginator("list_objects_v2")
    for page in paginator.paginate(Bucket=bucket, Prefix="cold_shards/"):
        for obj in page.get("Contents", []):
            key = obj.get("Key", "")
            if key.endswith("airfare_index.db.gz"):
                keys.append(key)

    if not keys:
        print("      [Cold Shards] No cold_shards/*airfare_index.db.gz files found in R2.")
        return []

    print(f"      [Cold Shards] Found {len(keys)} compressed shard(s) in R2; streaming for rebuild...")
    with tempfile.TemporaryDirectory(prefix="airfarex_cold_shards_") as tmp_dir:
        tmp_path = Path(tmp_dir)
        for key in sorted(keys):
            gz_file = tmp_path / Path(key).name
            db_file = tmp_path / Path(key).name.removesuffix(".gz")
            client.download_file(bucket, key, str(gz_file))
            with gzip.open(gz_file, "rb") as f_in, db_file.open("wb") as f_out:
                shutil.copyfileobj(f_in, f_out)
            gz_file.unlink(missing_ok=True)
        return load_all_sqlite_shards(str(tmp_path))


def main() -> None:
    started_at = time.monotonic()
    default_api_url = (os.getenv("UPSTREAM_API_URL") or "").strip() or DEFAULT_UPSTREAM_API_URL

    parser = argparse.ArgumentParser(description="AirFareX Unified & Incremental R2 Pipeline")
    parser.add_argument("--source", choices=["api", "sqlite", "local_json"], default="sqlite")
    parser.add_argument("--api-url", default=default_api_url)
    parser.add_argument("--sqlite-path", default=str(DEFAULT_SQLITE_DIR), help="Path to SIH26 folder or single .db file")
    parser.add_argument("--hours-back", type=int, default=720, help="Rolling lookback hours (ignored if --days-back or --dates is set)")
    parser.add_argument("--days-back", type=int, default=None, help="Exact IST calendar days to fetch from API (e.g. 2 = yesterday + today)")
    parser.add_argument("--dates", type=str, default=None, help="Comma-separated IST dates YYYY-MM-DD to refresh from API (overrides --days-back)")
    parser.add_argument("--sync-r2", action="store_true", help="Download existing Parquet + bundle from Cloudflare R2 before merging")
    parser.add_argument("--include-r2-cold-shards", action="store_true", help="During --source sqlite rebuilds, also include R2 cold_shards/*.db.gz")
    parser.add_argument("--allow-bootstrap", action="store_true", help="Allow incremental API run to initialize a brand-new R2 Parquet when none exists")
    parser.add_argument("--save-raw-json", action="store_true", help="Also write consolidated raw JSON archive")
    parser.add_argument("--upload-r2", action="store_true", help="Upload Parquet + RAM bundle to Cloudflare R2")
    args = parser.parse_args()

    api_url = (args.api_url or "").strip() or DEFAULT_UPSTREAM_API_URL

    print("=" * 72)
    print("AIRFAREX UNIFIED PIPELINE (INCREMENTAL R2 -> ZSTD PARQUET)")
    print("=" * 72)

    methodology = load_methodology_pack(PROJECT_ROOT / "config" / "methodology.yaml")
    allowed_routes = set(methodology["route_weights"].keys())

    hist_clean_df = pd.DataFrame()
    old_bundle: dict[str, Any] | None = None
    replaced_dates_iso: set[str] = set()
    r2_parquet_loaded = False

    if args.sync_r2:
        print("[0/5] Syncing existing historical artifacts from Cloudflare R2...")
        pq_ok, bundle_ok = download_r2_artifacts(LOCAL_PARQUET_PATH, DASHBOARD_BUNDLE_PATH)
        if pq_ok:
            hist_clean_df = read_clean_parquet(LOCAL_PARQUET_PATH)
            r2_parquet_loaded = not hist_clean_df.empty
            if r2_parquet_loaded:
                print(
                    f"      Loaded R2 history: {len(hist_clean_df):,} clean rows "
                    f"({hist_clean_df['collection_date'].min()} -> {hist_clean_df['collection_date'].max()})"
                )
        else:
            print("      No existing Parquet in R2 (or R2 sync returned empty).")

        if bundle_ok:
            old_bundle = _load_local_bundle(DASHBOARD_BUNDLE_PATH)
            print("      Loaded existing dashboard_bundle.json from R2.")
        else:
            print("      No existing dashboard_bundle.json in R2 yet.")
    else:
        old_bundle = _load_local_bundle(DASHBOARD_BUNDLE_PATH)

    incremental_api_mode = args.source == "api" and (args.dates is not None or args.days_back is not None)

    # Zero-data-loss guard: never silently overwrite multi-month R2 history with a 2-day slice
    if incremental_api_mode and args.sync_r2 and args.upload_r2 and not r2_parquet_loaded and not args.allow_bootstrap:
        raise RuntimeError(
            "Safety abort: --sync-r2 loaded 0 historical rows before an incremental API upload. "
            "Refusing to overwrite R2 history with a partial window. "
            "Verify R2 credentials/connectivity, or pass --allow-bootstrap for a first-time initialization."
        )

    if incremental_api_mode:
        target_dates = _parse_explicit_dates(args.dates) if args.dates else _recent_ist_dates(args.days_back)
        print(f"[1/5] Incremental API fetch for IST calendar dates: {', '.join(target_dates)}")
        _wake_upstream_api(api_url)

        new_clean_frames: list[pd.DataFrame] = []
        daily_reports: dict[str, dict[str, Any]] = {}
        raw_archive_batch: list[dict[str, Any]] = []
        total_incoming_raw = 0

        for d_str in target_dates:
            incoming_day = _fetch_api_with_retry(api_url=api_url, target_date=d_str)
            total_incoming_raw += len(incoming_day)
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
                replaced_dates_iso.update(
                    _date_key_series(day_clean_df["collection_date"]).dropna().unique().tolist()
                )

        if total_incoming_raw == 0:
            raise RuntimeError(
                f"Upstream API returned 0 raw rows across all requested dates ({', '.join(target_dates)}). "
                "Aborting before modifying R2 artifacts."
            )

        if args.save_raw_json and raw_archive_batch:
            RAW_JSON_PATH.parent.mkdir(parents=True, exist_ok=True)
            tmp_raw = RAW_JSON_PATH.with_suffix(".tmp.json")
            with tmp_raw.open("w", encoding="utf-8") as f:
                json.dump({"raw_fares": raw_archive_batch}, f, separators=(",", ":"))
            tmp_raw.replace(RAW_JSON_PATH)

        print("[2/5] Merging cleaned calendar days with R2 historical Parquet...")
        if not hist_clean_df.empty and replaced_dates_iso:
            hist_date_keys = _date_key_series(hist_clean_df["collection_date"])
            kept_hist = hist_clean_df[~hist_date_keys.isin(replaced_dates_iso)].copy()
        else:
            kept_hist = hist_clean_df.copy()

        frames_to_concat = [df for df in [kept_hist, *new_clean_frames] if not df.empty]
        if not frames_to_concat:
            raise RuntimeError("No historical or incoming airfare observations available to process.")

        clean_df = pd.concat(frames_to_concat, ignore_index=True)
        present_dedup = [c for c in DEDUP_COLS if c in clean_df.columns]
        if present_dedup:
            clean_df = clean_df.drop_duplicates(subset=present_dedup, keep="first").reset_index(drop=True)

        # Conservation guard: merged dataset must never shrink below retained history
        if not kept_hist.empty and len(clean_df) < len(kept_hist):
            raise RuntimeError(
                f"Row conservation guard failed: merged clean_df ({len(clean_df):,}) < "
                f"retained history ({len(kept_hist):,})."
            )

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
            _wake_upstream_api(api_url)
            incoming = _fetch_api_with_retry(api_url=api_url, hours_back=args.hours_back)
            raw_records, added = merge_raw_records(existing_raw, incoming)
            print(f"      Fetched {len(incoming):,} from API | Added {added:,} new unique records")
        elif args.source == "sqlite":
            print(f"      Scanning '*airfare_index.db' shards in: {args.sqlite_path}")
            incoming = load_all_sqlite_shards(args.sqlite_path)
            raw_records, _ = merge_raw_records(existing_raw, incoming)

            # Also pick up local SIH26 backups/cold_shards/*.db if present
            local_cold_dir = Path(args.sqlite_path) / "backups" / "cold_shards"
            if local_cold_dir.is_dir():
                cold_local = load_all_sqlite_shards(str(local_cold_dir))
                if cold_local:
                    raw_records, cold_added = merge_raw_records(raw_records, cold_local)
                    print(f"      Merged local cold shards ({local_cold_dir}): +{cold_added:,} unique rows")

            if args.include_r2_cold_shards:
                cold_r2 = _load_r2_cold_shards()
                if cold_r2:
                    raw_records, r2_added = merge_raw_records(raw_records, cold_r2)
                    print(f"      Merged R2 cold shards: +{r2_added:,} unique rows")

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

    # Deterministic sort improves ZSTD Parquet compression & reproducible builds
    present_sort = [c for c in SORT_COLS if c in clean_df.columns]
    if present_sort:
        clean_df = clean_df.sort_values(present_sort, kind="mergesort").reset_index(drop=True)

    print("[4/5] Writing ZSTD Parquet & pre-computed RAM dashboard bundle...")
    pq_path = write_clean_parquet(clean_df, LOCAL_PARQUET_PATH)
    pq_mb = pq_path.stat().st_size / (1024 * 1024)

    existing_pub = None
    if old_bundle and old_bundle.get("daily_series"):
        try:
            existing_pub = pd.DataFrame(old_bundle["daily_series"])
            if replaced_dates_iso and "collection_date" in existing_pub.columns:
                pub_date_keys = _date_key_series(existing_pub["collection_date"])
                existing_pub = existing_pub[~pub_date_keys.isin(replaced_dates_iso)].reset_index(drop=True)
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
    elapsed_s = time.monotonic() - started_at
    print("=" * 72)
    print(f"PIPELINE COMPLETE in {elapsed_s:.1f}s")
    print("=" * 72)


if __name__ == "__main__":
    main()
