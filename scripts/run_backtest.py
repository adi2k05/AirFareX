from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.airfarex.backtest import run_full_backtest_suite
from src.airfarex.index_engine import load_methodology_pack
from src.airfarex.ingestion import load_all_sqlite_shards, load_raw_json, normalize_raw_records
from src.airfarex.quality import build_item_day_df, clean_and_audit_observations
from src.airfarex.store import (
    BACKTEST_REPORT_PATH,
    DASHBOARD_BUNDLE_PATH,
    LOCAL_PARQUET_PATH,
    download_r2_artifacts,
    read_clean_parquet,
)


def main() -> None:
    parser = argparse.ArgumentParser(description="AirFareX Reproducible Back-Test Runner (SIH26056 R13)")
    parser.add_argument(
        "--sync-r2",
        action="store_true",
        help="Download latest clean_observations.parquet from Cloudflare R2 if not present locally",
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        help="Exit non-zero if any known-answer shock test or replay/no-look-ahead test fails",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=BACKTEST_REPORT_PATH,
        help=f"Output JSON path (default: {BACKTEST_REPORT_PATH})",
    )
    args = parser.parse_args()

    methodology = load_methodology_pack(PROJECT_ROOT / "config" / "methodology.yaml")
    allowed_routes = set(methodology["route_weights"].keys())

    if args.sync_r2 and not LOCAL_PARQUET_PATH.exists():
        print("Syncing clean_observations.parquet from Cloudflare R2...")
        download_r2_artifacts(LOCAL_PARQUET_PATH, DASHBOARD_BUNDLE_PATH)

    if LOCAL_PARQUET_PATH.exists():
        clean_df = read_clean_parquet(LOCAL_PARQUET_PATH)
        item_day_df = build_item_day_df(clean_df)
    else:
        raw_json = PROJECT_ROOT / "data" / "raw" / "airfare_index.json"
        sqlite_dir = PROJECT_ROOT.parent / "SIH26"

        records = load_raw_json(raw_json)
        if not records and sqlite_dir.exists():
            records = load_all_sqlite_shards(sqlite_dir)
        if not records:
            raise FileNotFoundError(
                "No Parquet or raw records available for back-test (run with --sync-r2 or run_daily_pipeline.py first)."
            )

        norm_df = normalize_raw_records(records)
        _, item_day_df, _ = clean_and_audit_observations(
            norm_df,
            methodology=methodology,
            allowed_routes=allowed_routes,
        )

    report = run_full_backtest_suite(item_day_df, methodology)

    output_path: Path = args.output
    output_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = output_path.with_suffix(".tmp.json")
    with tmp_path.open("w", encoding="utf-8") as f:
        json.dump(report, f, indent=2, default=str)
    tmp_path.replace(output_path)

    print("=" * 72)
    print("AIRFAREX REPRODUCIBLE BACK-TEST REPORT (SIH26056 R13)")
    print("=" * 72)
    print("Known-Answer Shock Tests:")
    all_known_pass = True
    for name, res in report.get("known_answer_tests", {}).items():
        passed = bool(res.get("passed"))
        all_known_pass = all_known_pass and passed
        print(f"  - {name}: PASS={passed} (actual={res.get('actual')}, expected={res.get('expected')})")

    rep = report.get("replay_test", {})
    replay_pass = bool(rep.get("passed"))
    print(f"Replay / No-Look-Ahead Test: PASS={replay_pass} (max_diff={rep.get('max_revision_diff')})")

    print("\nMoSPI CPI 2024 Airfare Benchmark Comparison (Sep 2026 = 100):")
    for ev in report.get("mospi_benchmark", {}).get("evaluations", []):
        diff = ev.get("diff_points")
        diff_str = f"{diff:+.2f} pts" if isinstance(diff, (int, float)) else "n/a"
        print(
            f"  - {ev.get('month')}: MoSPI={ev.get('mospi_rebased')} vs APIx-21={ev.get('apix_21')} "
            f"(diff={diff_str}, verdict={ev.get('verdict')})"
        )
    print(f"\nSaved full JSON report to: {output_path}")

    if args.strict and (not all_known_pass or not replay_pass):
        raise SystemExit(
            f"Strict back-test gate failed (known_answer_pass={all_known_pass}, replay_pass={replay_pass})."
        )


if __name__ == "__main__":
    main()
