from __future__ import annotations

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
from src.airfarex.store import BACKTEST_REPORT_PATH, LOCAL_PARQUET_PATH, read_clean_parquet


def main() -> None:
    methodology = load_methodology_pack(PROJECT_ROOT / "config" / "methodology.yaml")
    allowed_routes = set(methodology["route_weights"].keys())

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
            raise FileNotFoundError("No Parquet or raw records available for back-test.")

        norm_df = normalize_raw_records(records)
        _, item_day_df, _ = clean_and_audit_observations(
            norm_df,
            methodology=methodology,
            allowed_routes=allowed_routes,
        )

    report = run_full_backtest_suite(item_day_df, methodology)
    BACKTEST_REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    with BACKTEST_REPORT_PATH.open("w", encoding="utf-8") as f:
        json.dump(report, f, indent=2, default=str)

    print("=" * 72)
    print("AIRFAREX REPRODUCIBLE BACK-TEST REPORT (SIH26056 R13)")
    print("=" * 72)
    print("Known-Answer Shock Tests:")
    for name, res in report["known_answer_tests"].items():
        print(f"  - {name}: PASS={res['passed']} (actual={res['actual']}, expected={res['expected']})")

    rep = report["replay_test"]
    print(f"Replay / No-Look-Ahead Test: PASS={rep['passed']} (max_diff={rep['max_revision_diff']})")

    print("\nMoSPI CPI 2024 Airfare Benchmark Comparison (Sep 2026 = 100):")
    for ev in report["mospi_benchmark"].get("evaluations", []):
        print(
            f"  - {ev['month']}: MoSPI={ev['mospi_rebased']} vs APIx-21={ev['apix_21']} "
            f"(diff={ev['diff_points']:+.2f} pts, verdict={ev['verdict']})"
        )
    print(f"\nSaved full JSON report to: {BACKTEST_REPORT_PATH}")


if __name__ == "__main__":
    main()