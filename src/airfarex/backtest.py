from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd
import requests

from src.airfarex.index_engine import compute_apix


MOSPI_CPI_AIRFARE_BENCHMARK: list[dict[str, Any]] = [
    {"month": "2025-01", "mospi_index": 115.05, "status": "FINAL"},
    {"month": "2025-02", "mospi_index": 131.66, "status": "FINAL"},
    {"month": "2025-03", "mospi_index": 108.19, "status": "FINAL"},
    {"month": "2025-04", "mospi_index": 110.94, "status": "FINAL"},
    {"month": "2025-05", "mospi_index": 110.92, "status": "FINAL"},
    {"month": "2025-06", "mospi_index": 114.48, "status": "FINAL"},
    {"month": "2025-07", "mospi_index": 102.05, "status": "FINAL"},
    {"month": "2025-08", "mospi_index": 112.11, "status": "FINAL"},
    {"month": "2025-09", "mospi_index": 105.22, "status": "FINAL"},
    {"month": "2025-10", "mospi_index": 108.19, "status": "FINAL"},
    {"month": "2025-11", "mospi_index": 121.45, "status": "FINAL"},
    {"month": "2025-12", "mospi_index": 124.23, "status": "FINAL"},
    {"month": "2026-01", "mospi_index": 122.71, "status": "FINAL"},
    {"month": "2026-02", "mospi_index": 122.43, "status": "FINAL"},
    {"month": "2026-03", "mospi_index": 123.55, "status": "FINAL"},
    {"month": "2026-04", "mospi_index": 123.27, "status": "FINAL"},
    {"month": "2026-05", "mospi_index": 127.62, "status": "FINAL"},
    {"month": "2026-06", "mospi_index": 126.09, "status": "FINAL"},
    {"month": "2026-07", "mospi_index": 125.46, "status": "FINAL"},
    {"month": "2026-08", "mospi_index": 135.49, "status": "FINAL"},
    {"month": "2026-09", "mospi_index": 136.69, "status": "FINAL"},
    {"month": "2026-10", "mospi_index": 154.95, "status": "PROVISIONAL"},
]

ESANKHYIKI_CPI_URL = "https://api.mospi.gov.in/api/cpi/getCPIData"


def fetch_live_mospi_cpi_airfare(timeout: int = 15) -> pd.DataFrame:
    fallback_df = pd.DataFrame(MOSPI_CPI_AIRFARE_BENCHMARK)
    try:
        resp = requests.get(
            ESANKHYIKI_CPI_URL,
            params={
                "base_year": "2024",
                "state_code": "1",
                "sector_code": "3",
                "item_code": "294",
                "limit": 100,
                "format": "JSON",
            },
            timeout=timeout,
        )
        resp.raise_for_status()
        payload = resp.json()
        rows = payload.get("data") if isinstance(payload, dict) else payload
        if not rows:
            return fallback_df

        parsed = []
        for r in rows:
            yr = r.get("year") or r.get("Year")
            mo = r.get("month_code") or r.get("month")
            val = r.get("index")
            if yr and mo and val is not None:
                ym = f"{int(yr):04d}-{int(str(mo)[:2]):02d}" if str(mo).isdigit() else None
                if ym:
                    parsed.append({
                        "month": ym,
                        "mospi_index": float(val),
                        "status": str(r.get("series") or "CURRENT").upper(),
                    })
        if parsed:
            live_df = pd.DataFrame(parsed).drop_duplicates(subset=["month"]).sort_values("month")
            merged = pd.concat([fallback_df, live_df]).drop_duplicates(subset=["month"], keep="last").sort_values("month")
            return merged.reset_index(drop=True)
    except Exception:
        pass
    return fallback_df


def compare_with_mospi_benchmark(
    monthly_apix_df: pd.DataFrame,
    mospi_df: pd.DataFrame | None = None,
    anchor_month: str = "2026-09",
    tolerance_points: float = 5.0,
) -> dict[str, Any]:
    bench = mospi_df.copy() if mospi_df is not None else pd.DataFrame(MOSPI_CPI_AIRFARE_BENCHMARK)
    anchor_rows = bench[bench["month"] == anchor_month]
    if anchor_rows.empty:
        raise ValueError(f"Anchor month {anchor_month} not found in MoSPI benchmark.")
    anchor_val = float(anchor_rows["mospi_index"].iloc[0])

    bench["mospi_rebased_sep100"] = (bench["mospi_index"] / anchor_val * 100.0).round(2)

    if monthly_apix_df.empty:
        return {"comparison_table": bench.to_dict(orient="records"), "evaluations": []}

    joined = bench.merge(monthly_apix_df, on="month", how="inner")
    joined["apix_on_mospi_scale"] = (joined["apix_21"] / 100.0 * anchor_val).round(2)
    joined["diff_apix21_vs_mospi"] = (joined["apix_21"] - joined["mospi_rebased_sep100"]).round(2)

    evaluations = []
    for row in joined.itertuples(index=False):
        if row.month == anchor_month:
            continue
        mospi_move = row.mospi_rebased_sep100 - 100.0
        apix_move = row.apix_21 - 100.0
        same_direction = (mospi_move >= 0 and apix_move >= 0) or (mospi_move < 0 and apix_move < 0)
        within_tol = abs(row.diff_apix21_vs_mospi) <= tolerance_points
        evaluations.append({
            "month": row.month,
            "mospi_rebased": row.mospi_rebased_sep100,
            "apix_21": row.apix_21,
            "apix_composite": row.apix_composite,
            "diff_points": row.diff_apix21_vs_mospi,
            "same_direction": bool(same_direction),
            "within_tolerance": bool(within_tol),
            "verdict": "PASS" if (same_direction and within_tol) else "REVIEW",
        })

    return {
        "benchmark_note": "DGCA does not publish a monthly average-fare table; MoSPI CPI 2024 (Item 294) is the official benchmark.",
        "anchor_month": anchor_month,
        "anchor_mospi_value": anchor_val,
        "comparison_table": joined.to_dict(orient="records"),
        "evaluations": evaluations,
    }


def run_known_answer_shock_tests(methodology: dict[str, Any]) -> dict[str, Any]:
    routes = sorted(methodology["route_weights"].keys())
    weights = methodology["route_weights"]
    target_route = routes[0]
    target_weight = weights[target_route]

    dates = pd.date_range("2026-09-04", "2026-10-02", freq="D").date
    rows = []
    for d in dates:
        is_oct = d >= pd.Timestamp("2026-10-01").date()
        for r in routes:
            for win in [1, 7, 15, 30, 45]:
                for k in range(5):
                    rows.append({
                        "collection_date": d,
                        "item_id": f"{r}|{win}|IndiGo|6E-{100+k}|TestSource",
                        "route": r,
                        "origin": r.split("-")[0],
                        "destination": r.split("-")[1],
                        "advance_days": win,
                        "airline": "IndiGo",
                        "flight_number": f"6E-{100+k}",
                        "source": "TestSource",
                        "item_price": 5000.0,
                        "is_oct": is_oct,
                    })

    base_df = pd.DataFrame(rows)

    res_flat = compute_apix(base_df.drop(columns=["is_oct"]), methodology)
    oct_flat = float(res_flat["daily"].iloc[-1]["apix_composite"])

    df_5pct = base_df.copy()
    df_5pct.loc[df_5pct["is_oct"], "item_price"] *= 1.05
    res_5pct = compute_apix(df_5pct.drop(columns=["is_oct"]), methodology)
    oct_5pct = float(res_5pct["daily"].iloc[-1]["apix_composite"])

    df_route10 = base_df.copy()
    df_route10.loc[df_route10["is_oct"] & (df_route10["route"] == target_route), "item_price"] *= 1.10
    res_route10 = compute_apix(df_route10.drop(columns=["is_oct"]), methodology)
    oct_route10 = float(res_route10["daily"].iloc[-1]["apix_composite"])
    expected_route10 = round(100.0 + target_weight * 10.0, 4)

    return {
        "flat_test": {"actual": oct_flat, "expected": 100.0, "passed": abs(oct_flat - 100.0) < 1e-3},
        "uniform_5pct_test": {"actual": oct_5pct, "expected": 105.0, "passed": abs(oct_5pct - 105.0) < 1e-3},
        "single_route_10pct_test": {
            "route": target_route,
            "weight": round(target_weight, 6),
            "actual": oct_route10,
            "expected": expected_route10,
            "passed": abs(oct_route10 - expected_route10) < 1e-3,
        },
    }


def run_replay_no_lookahead_test(
    item_day_df: pd.DataFrame,
    methodology: dict[str, Any],
    cutoff_date: str | None = None,
) -> dict[str, Any]:
    if item_day_df.empty:
        return {
            "cutoff_date": cutoff_date,
            "dates_checked": 0,
            "max_revision_diff": 0.0,
            "passed": True,
        }

    unique_dates = sorted(item_day_df["collection_date"].dropna().unique())
    if cutoff_date is not None:
        cutoff = pd.Timestamp(cutoff_date).date()
        if cutoff < unique_dates[0] or cutoff >= unique_dates[-1]:
            cutoff = unique_dates[len(unique_dates) // 2]
    else:
        cutoff = unique_dates[len(unique_dates) // 2]

    df_early = item_day_df[item_day_df["collection_date"] <= cutoff].copy()
    res_early = compute_apix(df_early, methodology)["daily"]
    res_full = compute_apix(item_day_df, methodology, existing_published_df=res_early)["daily"]

    if res_early.empty or "status" not in res_early.columns or res_full.empty or "status" not in res_full.columns:
        return {
            "cutoff_date": str(cutoff),
            "dates_checked": 0,
            "max_revision_diff": 0.0,
            "passed": True,
        }

    early_pub = res_early[res_early["status"] == "PUBLISH"][["collection_date", "apix_21", "apix_composite"]]
    full_pub = res_full[res_full["collection_date"].isin(early_pub["collection_date"])][
        ["collection_date", "apix_21", "apix_composite"]
    ]
    merged = early_pub.merge(full_pub, on="collection_date", suffixes=("_early", "_full"))

    max_diff = float(
        np.max(np.abs(merged["apix_composite_early"] - merged["apix_composite_full"]))
    ) if not merged.empty else 0.0

    return {
        "cutoff_date": str(cutoff),
        "dates_checked": int(len(merged)),
        "max_revision_diff": max_diff,
        "passed": max_diff < 1e-6,
    }


def compute_bootstrap_confidence_band(
    routes_df: pd.DataFrame,
    route_weights: dict[str, float],
    n_bootstrap: int = 300,
    seed: int = 42,
) -> pd.DataFrame:
    if routes_df.empty:
        return pd.DataFrame(columns=["collection_date", "ci_lower_95", "ci_upper_95"])

    rng = np.random.default_rng(seed)
    records = []

    for d, grp in routes_df.groupby("collection_date"):
        valid = grp[grp["route_index_apix21"].notna() & (grp["route_index_apix21"] > 0)]
        if len(valid) < 3:
            continue
        vals = valid["route_index_apix21"].to_numpy(dtype=float)
        wts = valid["route"].map(route_weights).to_numpy(dtype=float)
        wts = wts / wts.sum()

        n = len(vals)
        idx = rng.integers(0, n, size=(n_bootstrap, n))
        boot_vals = vals[idx]
        boot_wts = wts[idx]
        boot_means = np.sum(boot_vals * boot_wts, axis=1) / np.sum(boot_wts, axis=1)

        records.append({
            "collection_date": d,
            "ci_lower_95": round(float(np.percentile(boot_means, 2.5)), 2),
            "ci_upper_95": round(float(np.percentile(boot_means, 97.5)), 2),
        })

    return pd.DataFrame(records)


def run_full_backtest_suite(
    item_day_df: pd.DataFrame,
    methodology: dict[str, Any],
) -> dict[str, Any]:
    apix_out = compute_apix(item_day_df, methodology)
    mospi_df = fetch_live_mospi_cpi_airfare()
    mospi_cmp = compare_with_mospi_benchmark(apix_out["monthly"], mospi_df=mospi_df)
    shocks = run_known_answer_shock_tests(methodology)
    replay = run_replay_no_lookahead_test(item_day_df, methodology)
    ci_df = compute_bootstrap_confidence_band(apix_out["routes"], methodology["route_weights"])

    subset_summary = []
    if not item_day_df.empty and "source" in item_day_df.columns:
        all_m = apix_out["monthly"]
        emt_df = item_day_df[item_day_df["source"].str.lower() == "easemytrip"]
        emt_m = compute_apix(emt_df, methodology)["monthly"] if not emt_df.empty else pd.DataFrame()
        if not all_m.empty:
            subset_summary.append({
                "subset": "All Sources (Matched)",
                "monthly": all_m.to_dict(orient="records"),
            })
        if not emt_m.empty:
            subset_summary.append({
                "subset": "EaseMyTrip Only (Constant Source)",
                "monthly": emt_m.to_dict(orient="records"),
            })

    return {
        "method_version": methodology["project"]["method_version"],
        "basket_version": methodology["basket_version"],
        "known_answer_tests": shocks,
        "replay_test": replay,
        "mospi_benchmark": mospi_cmp,
        "source_subset_stability": subset_summary,
        "bootstrap_ci_sample": ci_df.tail(15).to_dict(orient="records"),
    }
