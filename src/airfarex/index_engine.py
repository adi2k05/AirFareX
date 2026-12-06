from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import yaml


def load_methodology_pack(
    methodology_path: str | Path = "config/methodology.yaml",
    basket_path: str | Path | None = None,
    lead_time_path: str | Path | None = None,
) -> dict[str, Any]:
    m_path = Path(methodology_path)
    with m_path.open("r", encoding="utf-8") as f:
        methodology = yaml.safe_load(f)

    root = m_path.parent.parent if m_path.parent.name == "config" else Path(".")
    b_path = Path(basket_path) if basket_path else root / methodology["basket"]["default_file"]
    l_path = Path(lead_time_path) if lead_time_path else root / methodology["basket"]["lead_time_weights_file"]

    basket_df = pd.read_csv(b_path)
    route_col = "route" if "route" in basket_df.columns else "sector"
    basket_df["route"] = (
        basket_df[route_col]
        .astype(str)
        .str.strip()
        .str.upper()
        .str.replace("_", "-", regex=False)
    )
    basket_df["weight"] = pd.to_numeric(basket_df["weight"], errors="raise")

    if (basket_df["weight"] < 0).any():
        raise ValueError("Basket weights cannot be negative.")
    weight_sum = float(basket_df["weight"].sum())
    if abs(weight_sum - 1.0) > 1e-4:
        raise ValueError(f"Basket weights must sum to 1.0, got {weight_sum:.6f}")
    basket_df["weight"] = basket_df["weight"] / weight_sum

    with l_path.open("r", encoding="utf-8") as f:
        lead_time_cfg = yaml.safe_load(f)

    ps_weights_raw = lead_time_cfg["ps_composite_weights"]
    ps_weights = {int(k): float(v) for k, v in ps_weights_raw.items()}
    if abs(sum(ps_weights.values()) - 1.0) > 1e-6:
        raise ValueError("PS composite lead-time weights must sum to 1.0.")

    methodology["lead_time"] = lead_time_cfg
    methodology["ps_composite_weights"] = ps_weights
    methodology["basket_df"] = basket_df
    methodology["route_weights"] = dict(zip(basket_df["route"], basket_df["weight"]))
    methodology["basket_version"] = (
        str(basket_df["version"].iloc[0]) if "version" in basket_df.columns and not basket_df.empty else "custom"
    )
    return methodology


def _geometric_mean(values: pd.Series | np.ndarray) -> float:
    arr = np.asarray(values, dtype=float)
    arr = arr[np.isfinite(arr) & (arr > 0)]
    if arr.size == 0:
        return float("nan")
    return float(np.exp(np.mean(np.log(arr))))


def _compute_reference_bases(
    df: pd.DataFrame,
    min_item_base_days: int,
) -> pd.DataFrame:
    if df.empty:
        return pd.DataFrame(columns=["item_id", "route", "advance_days", "base_price", "base_days"])

    work = df[["item_id", "route", "advance_days", "item_price"]].copy()
    work["_log_p"] = np.log(work["item_price"])
    grouped = (
        work.groupby(["item_id", "route", "advance_days"], as_index=False)
        .agg(
            base_days=("item_price", "count"),
            mean_log_p=("_log_p", "mean"),
        )
    )
    grouped = grouped[grouped["base_days"] >= min_item_base_days].copy()
    grouped["base_price"] = np.exp(grouped["mean_log_p"])
    return grouped[["item_id", "route", "advance_days", "base_price", "base_days"]]


def _compute_period_cells_and_routes(
    period_df: pd.DataFrame,
    bases_df: pd.DataFrame,
    prior_cell_state: dict[tuple[str, int], float],
    expected_routes: list[str],
    ps_weights: dict[int, float],
    headline_window: int,
    proxy_windows: list[int],
    min_cell_items: int,
    index_base: float,
) -> tuple[pd.DataFrame, pd.DataFrame, dict[tuple[str, int], float]]:
    all_windows = sorted(set(ps_weights.keys()) | {headline_window} | set(proxy_windows))
    dates = sorted(period_df["collection_date"].dropna().unique())

    if not dates or bases_df.empty:
        return pd.DataFrame(), pd.DataFrame(), prior_cell_state

    matched = period_df.merge(
        bases_df[["item_id", "base_price"]],
        on="item_id",
        how="inner",
    )
    matched["log_rel"] = np.log(matched["item_price"] / matched["base_price"])

    raw_cells = (
        matched.groupby(["collection_date", "route", "advance_days"], as_index=False)
        .agg(
            matched_items=("log_rel", "count"),
            mean_log_rel=("log_rel", "mean"),
        )
    )
    raw_cells["raw_cell_rel"] = index_base * np.exp(raw_cells["mean_log_rel"])
    observed_lookup = {
        (row.collection_date, row.route, int(row.advance_days)): (float(row.raw_cell_rel), int(row.matched_items))
        for row in raw_cells.itertuples(index=False)
    }

    cell_records: list[dict[str, Any]] = []
    route_records: list[dict[str, Any]] = []
    cell_state = dict(prior_cell_state)

    for d in dates:
        for route in expected_routes:
            day_avail_rels: dict[int, float] = {}
            day_avail_changes: list[float] = []

            for win in all_windows:
                obs = observed_lookup.get((d, route, win))
                if obs is not None and obs[1] >= min_cell_items and np.isfinite(obs[0]) and obs[0] > 0:
                    val, n_items = obs
                    day_avail_rels[win] = val
                    prev_val = cell_state.get((route, win))
                    if prev_val and prev_val > 0:
                        day_avail_changes.append(val / prev_val)

            route_change_factor = _geometric_mean(np.array(day_avail_changes)) if day_avail_changes else 1.0
            if not np.isfinite(route_change_factor) or route_change_factor <= 0:
                route_change_factor = 1.0

            final_win_values: dict[int, float] = {}
            total_matched_route = 0
            imputed_cells_route = 0

            for win in all_windows:
                obs = observed_lookup.get((d, route, win))
                if win in day_avail_rels:
                    val = day_avail_rels[win]
                    n_items = obs[1] if obs else 0
                    is_imputed = False
                else:
                    prev_val = cell_state.get((route, win))
                    if prev_val and prev_val > 0:
                        val = prev_val * route_change_factor
                    elif day_avail_rels:
                        val = _geometric_mean(np.array(list(day_avail_rels.values())))
                    else:
                        val = float("nan")
                    n_items = obs[1] if obs else 0
                    is_imputed = True
                    imputed_cells_route += 1

                if np.isfinite(val) and val > 0:
                    cell_state[(route, win)] = val
                    final_win_values[win] = val
                    total_matched_route += n_items

                cell_records.append({
                    "collection_date": d,
                    "route": route,
                    "advance_days": win,
                    "cell_relative": round(val, 6) if np.isfinite(val) else np.nan,
                    "matched_items": n_items,
                    "is_imputed": is_imputed,
                })

            ps_logs = []
            ps_w_sum = 0.0
            for win, w in ps_weights.items():
                v = final_win_values.get(win)
                if v is not None and np.isfinite(v) and v > 0:
                    ps_logs.append(w * np.log(v))
                    ps_w_sum += w
            route_ps5 = float(np.exp(sum(ps_logs) / ps_w_sum)) if ps_w_sum > 0 else float("nan")

            obs_21 = observed_lookup.get((d, route, headline_window))
            if obs_21 is not None and obs_21[1] >= min_cell_items and np.isfinite(obs_21[0]) and obs_21[0] > 0:
                route_apix21 = obs_21[0]
                t21_mode = "observed"
            else:
                proxy_vals = [
                    final_win_values[pw]
                    for pw in proxy_windows
                    if pw in final_win_values and np.isfinite(final_win_values[pw]) and final_win_values[pw] > 0
                ]
                route_apix21 = _geometric_mean(np.array(proxy_vals)) if proxy_vals else float("nan")
                t21_mode = "interim_15_30_geomean"

            route_records.append({
                "collection_date": d,
                "route": route,
                "route_rel_ps5": route_ps5,
                "route_rel_apix21": route_apix21,
                "t21_mode": t21_mode,
                "matched_items": total_matched_route,
                "imputed_cells": imputed_cells_route,
            })

    return pd.DataFrame(cell_records), pd.DataFrame(route_records), cell_state


def compute_apix(
    item_day_df: pd.DataFrame,
    methodology: dict[str, Any],
    existing_published_df: pd.DataFrame | None = None,
) -> dict[str, Any]:
    base_cfg = methodology["base_period"]
    idx_cfg = methodology["index_parameters"]
    lead_cfg = methodology["lead_time"]

    base_start = pd.Timestamp(base_cfg["start_date"]).date()
    base_end = pd.Timestamp(base_cfg["end_date"]).date()
    index_base = float(base_cfg.get("index_base", 100.0))

    formula = str(idx_cfg.get("formula", "monthly_linked_matched_jevons"))
    min_base_days = int(idx_cfg.get("min_item_base_days", 5))
    min_cell_items = int(idx_cfg.get("min_matched_items_per_cell", 5))
    min_weight_cov = float(idx_cfg.get("min_weight_coverage_ratio", 0.90))
    min_publish_days = int(idx_cfg.get("min_publish_days_per_month", 20))
    freeze_vintages = bool(idx_cfg.get("freeze_published_vintages", True))

    route_weights: dict[str, float] = methodology["route_weights"]
    expected_routes = sorted(route_weights.keys())
    ps_weights: dict[int, float] = methodology["ps_composite_weights"]
    headline_window = int(lead_cfg.get("headline_window", 21))
    proxy_windows = [int(w) for w in lead_cfg.get("interim_t21_proxy_windows", [15, 30])]

    if item_day_df.empty:
        return {
            "daily": pd.DataFrame(),
            "weekly": pd.DataFrame(),
            "monthly": pd.DataFrame(),
            "routes": pd.DataFrame(),
            "cells": pd.DataFrame(),
            "metadata": {"status": "EMPTY_INPUT"},
        }

    work = item_day_df[item_day_df["route"].isin(route_weights)].copy()
    work["collection_date"] = pd.to_datetime(work["collection_date"]).dt.date
    work = work[work["collection_date"] >= base_start].copy()
    work["ym"] = pd.to_datetime(work["collection_date"]).dt.strftime("%Y-%m")

    base_ym = pd.Timestamp(base_start).strftime("%Y-%m")
    months = sorted(work["ym"].unique())

    sep_window_df = work[(work["collection_date"] >= base_start) & (work["collection_date"] <= base_end)]
    sep_bases = _compute_reference_bases(sep_window_df, min_item_base_days=min_base_days)

    all_cells: list[pd.DataFrame] = []
    all_routes: list[pd.DataFrame] = []
    all_daily: list[dict[str, Any]] = []

    active_bases = sep_bases
    prev_level_ps5 = index_base
    prev_level_apix21 = index_base
    cell_state_ps5: dict[tuple[str, int], float] = {}

    for ym in months:
        m_df = work[work["ym"] == ym]
        if m_df.empty:
            continue

        if ym != base_ym and formula == "monthly_linked_matched_jevons":
            prev_ym_idx = months.index(ym) - 1
            if prev_ym_idx >= 0:
                prev_ym = months[prev_ym_idx]
                prev_publish_dates = {
                    row["collection_date"]
                    for row in all_daily
                    if row["ym"] == prev_ym and row["status"] == "PUBLISH"
                }
                prev_m_df = work[(work["ym"] == prev_ym) & (work["collection_date"].isin(prev_publish_dates))]
                candidate_bases = _compute_reference_bases(prev_m_df, min_item_base_days=min_base_days)
                if not candidate_bases.empty:
                    active_bases = candidate_bases
                    cell_state_ps5 = {}

        cells_m, routes_m, cell_state_ps5 = _compute_period_cells_and_routes(
            period_df=m_df,
            bases_df=active_bases,
            prior_cell_state=cell_state_ps5,
            expected_routes=expected_routes,
            ps_weights=ps_weights,
            headline_window=headline_window,
            proxy_windows=proxy_windows,
            min_cell_items=min_cell_items,
            index_base=index_base,
        )
        if routes_m.empty:
            continue

        routes_m["weight"] = routes_m["route"].map(route_weights)
        routes_m["route_index_ps5"] = prev_level_ps5 * (routes_m["route_rel_ps5"] / index_base)
        routes_m["route_index_apix21"] = prev_level_apix21 * (routes_m["route_rel_apix21"] / index_base)
        routes_m["weighted_contrib_ps5"] = routes_m["route_index_ps5"] * routes_m["weight"]
        routes_m["weighted_contrib_apix21"] = routes_m["route_index_apix21"] * routes_m["weight"]

        all_cells.append(cells_m)
        all_routes.append(routes_m)

        for d, grp in routes_m.groupby("collection_date"):
            valid_ps5 = grp[grp["route_index_ps5"].notna() & (grp["route_index_ps5"] > 0)]
            valid_21 = grp[grp["route_index_apix21"].notna() & (grp["route_index_apix21"] > 0)]

            cov_ps5 = float(valid_ps5["weight"].sum())
            cov_21 = float(valid_21["weight"].sum())
            routes_present = int(len(valid_ps5))
            matched_quotes = int(grp["matched_items"].sum())

            if cov_ps5 >= min_weight_cov:
                nat_ps5 = float(valid_ps5["weighted_contrib_ps5"].sum() / cov_ps5)
                status = "PUBLISH"
            else:
                nat_ps5 = float("nan")
                status = "HOLD"

            if cov_21 >= min_weight_cov:
                nat_21 = float(valid_21["weighted_contrib_apix21"].sum() / cov_21)
            else:
                nat_21 = float("nan")

            t21_modes = set(grp["t21_mode"].dropna().unique())
            t21_source = "observed" if t21_modes == {"observed"} else "interim_15_30_geomean"

            all_daily.append({
                "collection_date": d,
                "ym": ym,
                "apix_21": round(nat_21, 4) if np.isfinite(nat_21) else np.nan,
                "apix_composite": round(nat_ps5, 4) if np.isfinite(nat_ps5) else np.nan,
                "routes_present": routes_present,
                "expected_routes": len(expected_routes),
                "weight_coverage": round(cov_ps5, 4),
                "matched_quotes": matched_quotes,
                "t21_source": t21_source,
                "status": status,
                "method_version": methodology["project"]["method_version"],
                "basket_version": methodology["basket_version"],
            })

        if formula == "monthly_linked_matched_jevons":
            pub_m = [r for r in all_daily if r["ym"] == ym and r["status"] == "PUBLISH"]
            if pub_m:
                if ym == base_ym:
                    base_mean_ps5 = _geometric_mean([r["apix_composite"] for r in pub_m])
                    base_mean_21 = _geometric_mean([r["apix_21"] for r in pub_m])
                    if np.isfinite(base_mean_ps5) and base_mean_ps5 > 0:
                        for r in pub_m:
                            r["apix_composite"] = round(r["apix_composite"] / base_mean_ps5 * index_base, 4)
                    if np.isfinite(base_mean_21) and base_mean_21 > 0:
                        for r in pub_m:
                            r["apix_21"] = round(r["apix_21"] / base_mean_21 * index_base, 4)
                    prev_level_ps5 = index_base
                    prev_level_apix21 = index_base
                else:
                    prev_level_ps5 = _geometric_mean([r["apix_composite"] for r in pub_m])
                    prev_level_apix21 = _geometric_mean([r["apix_21"] for r in pub_m])

    daily_df = pd.DataFrame(all_daily).drop(columns=["ym"], errors="ignore")

    if freeze_vintages and existing_published_df is not None and not existing_published_df.empty and not daily_df.empty:
        frozen = existing_published_df[existing_published_df["status"] == "PUBLISH"].copy()
        frozen["collection_date"] = pd.to_datetime(frozen["collection_date"]).dt.date
        frozen_dates = set(frozen["collection_date"])
        daily_df = pd.concat(
            [frozen, daily_df[~daily_df["collection_date"].isin(frozen_dates)]],
            ignore_index=True,
        ).sort_values("collection_date").reset_index(drop=True)

    weekly_df = pd.DataFrame()
    monthly_df = pd.DataFrame()

    if not daily_df.empty:
        pub = daily_df[daily_df["status"] == "PUBLISH"].copy()
        if not pub.empty:
            ts = pd.to_datetime(pub["collection_date"])
            pub["week"] = ts.dt.to_period("W").astype(str)
            pub["month"] = ts.dt.to_period("M").astype(str)

            weekly_df = (
                pub.groupby("week", as_index=False)
                .agg(
                    apix_21=("apix_21", _geometric_mean),
                    apix_composite=("apix_composite", _geometric_mean),
                    publish_days=("collection_date", "count"),
                    matched_quotes=("matched_quotes", "sum"),
                )
            )
            weekly_df["apix_21"] = weekly_df["apix_21"].round(4)
            weekly_df["apix_composite"] = weekly_df["apix_composite"].round(4)

            monthly_df = (
                pub.groupby("month", as_index=False)
                .agg(
                    apix_21=("apix_21", _geometric_mean),
                    apix_composite=("apix_composite", _geometric_mean),
                    publish_days=("collection_date", "count"),
                    matched_quotes=("matched_quotes", "sum"),
                )
            )
            monthly_df["apix_21"] = monthly_df["apix_21"].round(4)
            monthly_df["apix_composite"] = monthly_df["apix_composite"].round(4)
            monthly_df["publication_flag"] = np.where(
                monthly_df["publish_days"] >= min_publish_days,
                "FINAL",
                "PROVISIONAL",
            )

    cells_df = pd.concat(all_cells, ignore_index=True) if all_cells else pd.DataFrame()
    routes_df = pd.concat(all_routes, ignore_index=True) if all_routes else pd.DataFrame()

    metadata = {
        "method_version": methodology["project"]["method_version"],
        "formula": formula,
        "basket_version": methodology["basket_version"],
        "base_period": f"{base_start.isoformat()} to {base_end.isoformat()}",
        "index_base": index_base,
        "headline_window": f"T+{headline_window}",
        "min_item_base_days": min_base_days,
        "min_matched_items_per_cell": min_cell_items,
        "min_weight_coverage_ratio": min_weight_cov,
        "publish_days": int((daily_df["status"] == "PUBLISH").sum()) if not daily_df.empty else 0,
        "hold_days": int((daily_df["status"] == "HOLD").sum()) if not daily_df.empty else 0,
    }

    return {
        "daily": daily_df,
        "weekly": weekly_df,
        "monthly": monthly_df,
        "routes": routes_df,
        "cells": cells_df,
        "metadata": metadata,
    }
