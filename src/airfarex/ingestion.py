from __future__ import annotations

import json
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from typing import Any

import pandas as pd
import requests


DEFAULT_UPSTREAM_API_URL = "https://airfarex-api.onrender.com/api/fares/raw"


def fetch_upstream_api(
    api_url: str = DEFAULT_UPSTREAM_API_URL,
    hours_back: int | None = 720,
    target_date: str | None = None,
    batch_size: int = 50_000,
    timeout: int = 180,
    max_retries: int = 5,
) -> list[dict[str, Any]]:
    all_records: list[dict[str, Any]] = []
    current_page = 1
    has_next = True

    with requests.Session() as session:
        session.headers.update({"User-Agent": "AirFareX-Pipeline/2.0"})

        while has_next:
            params: dict[str, Any] = {"page": current_page, "size": batch_size}
            if target_date:
                params["date"] = target_date
            elif hours_back is not None:
                params["hours_back"] = hours_back

            payload = None
            for attempt in range(1, max_retries + 1):
                try:
                    resp = session.get(api_url, params=params, timeout=timeout)
                    if resp.status_code in (429, 502, 503, 504):
                        raise requests.exceptions.HTTPError(
                            f"{resp.status_code} Server Error for url: {resp.url}",
                            response=resp,
                        )
                    resp.raise_for_status()
                    payload = resp.json()
                    break
                except (requests.exceptions.RequestException, ValueError) as exc:
                    if attempt == max_retries:
                        raise
                    sleep_s = min(5 * (2 ** (attempt - 1)), 60)
                    print(
                        f"      [warn] Page {current_page} attempt {attempt}/{max_retries} failed ({exc}); "
                        f"retrying in {sleep_s}s..."
                    )
                    time.sleep(sleep_s)

            if isinstance(payload, dict):
                if payload.get("status") not in (None, "ok", "SUCCESS"):
                    raise RuntimeError(f"Upstream API error on page {current_page}: {payload}")
                records = payload.get("data") or payload.get("raw_fares") or []
                pagination = payload.get("pagination", {})
                has_next = bool(pagination.get("has_next", False))
            elif isinstance(payload, list):
                records = payload
                has_next = False
            else:
                raise ValueError("Unexpected upstream API payload format.")

            all_records.extend(records)
            current_page += 1

    return all_records


def _connect_sqlite_readonly(db_path: Path) -> sqlite3.Connection:
    """Opens SQLite in strict read-only mode so SIH26 .db files are never dirtied in Git."""
    conn = sqlite3.connect(db_path, timeout=30)
    conn.execute("PRAGMA query_only = ON;")
    conn.execute("PRAGMA busy_timeout = 30000;")
    return conn


def load_sqlite_raw_fares(
    db_path: str | Path,
    min_timestamp: str | None = None,
) -> list[dict[str, Any]]:
    db_path = Path(db_path)
    if not db_path.exists():
        raise FileNotFoundError(f"SQLite database not found: {db_path}")

    with closing(_connect_sqlite_readonly(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        tbl = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='raw_fares'"
        ).fetchone()
        if not tbl:
            return []

        cols_info = conn.execute("PRAGMA table_info(raw_fares)").fetchall()
        available_cols = {row["name"] for row in cols_info}

        wanted = [
            "id", "timestamp", "airline", "route", "advance_window_days",
            "base_fare", "taxes_fees", "fees", "total_fare", "ota_source",
            "departure_time", "arrival_time", "flight_no", "flight_number",
            "travel_date", "fare_class", "stops", "availability", "fare_split_method",
        ]
        selected = [c for c in wanted if c in available_cols]
        if not selected:
            return []

        sql = f"SELECT {', '.join(selected)} FROM raw_fares"
        params: tuple[Any, ...] = ()
        if min_timestamp:
            sql += " WHERE timestamp > ?"
            params = (min_timestamp,)
        sql += " ORDER BY id ASC"

        rows = conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows]


def load_all_sqlite_shards(
    target_path: str | Path,
    min_timestamp: str | None = None,
) -> list[dict[str, Any]]:
    """
    Dynamically discover and load every `*airfare_index.db` shard in a directory
    (e.g., sep_airfare_index.db, oct1_airfare_index.db, nov1_airfare_index.db,
    airfare_index.db), or load a single .db file if a file path is passed.
    """
    p = Path(target_path)
    if p.is_file():
        db_files = [p]
    elif p.is_dir():
        matched = list(p.glob("*airfare_index.db"))
        if not matched:
            raise FileNotFoundError(f"No '*airfare_index.db' files found in {p}")

        def _shard_sort_key(db_file: Path) -> tuple[int, str]:
            if db_file.name.lower() == "airfare_index.db":
                return (1, "9999-12-31")
            try:
                with closing(_connect_sqlite_readonly(db_file)) as conn:
                    min_ts = conn.execute("SELECT MIN(timestamp) FROM raw_fares").fetchone()[0]
                    return (0, str(min_ts or db_file.name))
            except sqlite3.Error:
                return (0, db_file.name)

        db_files = sorted(matched, key=_shard_sort_key)
    else:
        raise FileNotFoundError(f"SQLite path not found: {p}")

    combined: list[dict[str, Any]] = []
    for db_file in db_files:
        rows = load_sqlite_raw_fares(db_file, min_timestamp=min_timestamp)
        print(f"      -> {db_file.name}: {len(rows):,} rows")
        combined.extend(rows)

    return combined


def load_raw_json(json_path: str | Path) -> list[dict[str, Any]]:
    json_path = Path(json_path)
    if not json_path.exists():
        return []

    with json_path.open("r", encoding="utf-8") as f:
        payload = json.load(f)

    if isinstance(payload, dict):
        records = payload.get("raw_fares") or payload.get("data") or []
    elif isinstance(payload, list):
        records = payload
    else:
        raise ValueError(f"Invalid JSON root structure in {json_path}")

    return records if isinstance(records, list) else []


def merge_raw_records(
    existing: list[dict[str, Any]],
    incoming: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], int]:
    def _key(r: dict[str, Any]) -> tuple[str, ...]:
        fn = r.get("flight_number") or r.get("flight_no") or ""
        return (
            str(r.get("timestamp", "")),
            str(r.get("ota_source") or r.get("source") or ""),
            str(r.get("route", "")),
            str(r.get("airline", "")),
            str(fn),
            str(r.get("advance_window_days") or r.get("advance_days") or ""),
            str(r.get("total_fare", "")),
            str(r.get("departure_time", "")),
        )

    seen = {_key(r) for r in existing if isinstance(r, dict)}
    merged = [r for r in existing if isinstance(r, dict)]
    added = 0

    for r in incoming:
        if not isinstance(r, dict):
            continue
        k = _key(r)
        if k not in seen:
            seen.add(k)
            merged.append(r)
            added += 1

    return merged, added


def normalize_raw_records(records: list[dict[str, Any]] | pd.DataFrame) -> pd.DataFrame:
    df = records.copy() if isinstance(records, pd.DataFrame) else pd.DataFrame(records)
    if df.empty:
        return pd.DataFrame(columns=[
            "raw_id", "collection_timestamp", "collection_date", "source",
            "route", "origin", "destination", "travel_date", "airline",
            "flight_number", "departure_time", "arrival_time", "fare_class",
            "stops", "advance_days", "base_fare", "taxes", "fees",
            "total_fare", "availability", "fare_split_method",
        ])

    out = pd.DataFrame(index=df.index)
    out["raw_id"] = df["id"] if "id" in df.columns else pd.Series(range(1, len(df) + 1), index=df.index)

    ts_col = "collection_timestamp" if "collection_timestamp" in df.columns else "timestamp"
    out["collection_timestamp"] = pd.to_datetime(df.get(ts_col), errors="coerce")
    out["collection_date"] = out["collection_timestamp"].dt.date

    src_col = "source" if "source" in df.columns else "ota_source"
    out["source"] = df.get(src_col, pd.Series("Unknown", index=df.index)).fillna("Unknown").astype(str).str.strip()

    if "route" in df.columns:
        route_clean = (
            df["route"]
            .fillna("")
            .astype(str)
            .str.strip()
            .str.upper()
            .str.replace("_", "-", regex=False)
        )
        parts = route_clean.str.split("-", n=1, expand=True)
        out["origin"] = parts[0].str.strip() if 0 in parts.columns else ""
        out["destination"] = parts[1].str.strip() if 1 in parts.columns else ""
        out["route"] = out["origin"] + "-" + out["destination"]
    else:
        out["origin"] = df.get("origin", pd.Series("", index=df.index)).fillna("").astype(str).str.strip().str.upper()
        out["destination"] = df.get("destination", pd.Series("", index=df.index)).fillna("").astype(str).str.strip().str.upper()
        out["route"] = out["origin"] + "-" + out["destination"]

    adv_col = "advance_days" if "advance_days" in df.columns else "advance_window_days"
    out["advance_days"] = pd.to_numeric(df.get(adv_col), errors="coerce")

    derived_travel = out["collection_timestamp"].dt.normalize() + pd.to_timedelta(out["advance_days"].fillna(0), unit="D")
    if "travel_date" in df.columns:
        parsed_travel = pd.to_datetime(df["travel_date"], errors="coerce")
        out["travel_date"] = parsed_travel.fillna(derived_travel).dt.date
    else:
        out["travel_date"] = derived_travel.dt.date

    out["airline"] = df.get("airline", pd.Series("", index=df.index)).fillna("").astype(str).str.strip()

    fn_series = None
    for candidate in ("flight_number", "flight_no"):
        if candidate in df.columns:
            s = df[candidate].fillna("").astype(str).str.strip()
            fn_series = s if fn_series is None else fn_series.where(fn_series != "", s)
    out["flight_number"] = fn_series if fn_series is not None else ""

    out["departure_time"] = (
        df["departure_time"].fillna("").astype(str).str.strip()
        if "departure_time" in df.columns
        else ""
    )
    out["arrival_time"] = (
        df["arrival_time"].fillna("").astype(str).str.strip()
        if "arrival_time" in df.columns
        else ""
    )
    out["fare_class"] = (
        df["fare_class"].fillna("Economy").astype(str).str.strip()
        if "fare_class" in df.columns
        else "Economy"
    )
    out["stops"] = (
        pd.to_numeric(df["stops"], errors="coerce")
        if "stops" in df.columns
        else pd.Series(pd.NA, index=df.index)
    )

    out["base_fare"] = pd.to_numeric(df.get("base_fare"), errors="coerce")
    tax_col = "taxes" if "taxes" in df.columns else "taxes_fees"
    out["taxes"] = pd.to_numeric(df.get(tax_col), errors="coerce")
    out["fees"] = pd.to_numeric(df["fees"], errors="coerce").fillna(0.0) if "fees" in df.columns else 0.0
    out["total_fare"] = pd.to_numeric(df.get("total_fare"), errors="coerce")

    if "availability" in df.columns:
        out["availability"] = df["availability"].fillna("available").astype(str).str.strip().str.lower()
    else:
        out["availability"] = out["total_fare"].notna().map({True: "available", False: "sold_out"})

    if "fare_split_method" in df.columns:
        out["fare_split_method"] = df["fare_split_method"].fillna("").astype(str).str.strip()
    else:
        out["fare_split_method"] = ""

    return out
