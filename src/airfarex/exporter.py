from __future__ import annotations

import hashlib
import io
import json
import os
import secrets
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pandas as pd


KEYS_STORE_PATH = Path(__file__).resolve().parents[2] / "config" / "api_keys.json"

DEMO_INSTITUTIONAL_KEY = os.getenv(
    "AIRFAREX_DEMO_API_KEY",
    "afx_nso_rbi_institutional_demo_2026",
)


def _hash_key(raw_key: str) -> str:
    return hashlib.sha256(raw_key.encode("utf-8")).hexdigest()


def _load_keys_registry() -> list[dict[str, Any]]:
    if not KEYS_STORE_PATH.exists():
        return []
    try:
        with KEYS_STORE_PATH.open("r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, list) else []
    except Exception:
        return []


def _save_keys_registry(records: list[dict[str, Any]]) -> None:
    KEYS_STORE_PATH.parent.mkdir(parents=True, exist_ok=True)
    with KEYS_STORE_PATH.open("w", encoding="utf-8") as f:
        json.dump(records, f, indent=2)


def generate_institutional_api_key(
    organization: str,
    contact_email: str,
    tier: str = "NSO_RBI_M2M",
) -> dict[str, Any]:
    raw_key = f"afx_live_{secrets.token_urlsafe(24)}"
    record = {
        "key_id": secrets.token_hex(6),
        "key_prefix": raw_key[:14] + "...",
        "key_hash": _hash_key(raw_key),
        "organization": organization.strip(),
        "contact_email": contact_email.strip(),
        "tier": tier,
        "rate_limit_per_min": 120,
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "active": True,
    }
    registry = _load_keys_registry()
    registry.append(record)
    _save_keys_registry(registry)

    return {
        "api_key": raw_key,
        "key_id": record["key_id"],
        "organization": record["organization"],
        "tier": record["tier"],
        "rate_limit_per_min": record["rate_limit_per_min"],
        "created_at_utc": record["created_at_utc"],
        "note": "Store this key securely; it is shown once.",
    }


def verify_institutional_api_key(api_key: str | None) -> dict[str, Any]:
    if not api_key:
        return {"valid": False, "reason": "Missing X-API-Key header"}

    if api_key.strip() == DEMO_INSTITUTIONAL_KEY:
        return {
            "valid": True,
            "organization": "MoSPI NSO / RBI Evaluation Sandbox",
            "tier": "INSTITUTIONAL_DEMO",
            "rate_limit_per_min": 120,
        }

    target_hash = _hash_key(api_key.strip())
    for rec in _load_keys_registry():
        if rec.get("active") and rec.get("key_hash") == target_hash:
            return {
                "valid": True,
                "key_id": rec.get("key_id"),
                "organization": rec.get("organization"),
                "tier": rec.get("tier"),
                "rate_limit_per_min": rec.get("rate_limit_per_min", 120),
            }

    return {"valid": False, "reason": "Invalid or revoked API key"}


def records_to_csv_bytes(records: list[dict[str, Any]]) -> bytes:
    if not records:
        return b""
    df = pd.DataFrame(records)
    return df.to_csv(index=False).encode("utf-8")


def build_nso_rbi_zip_archive(bundle: dict[str, Any]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("apix_daily_series.csv", records_to_csv_bytes(bundle.get("daily_series", [])))
        zf.writestr("apix_weekly_series.csv", records_to_csv_bytes(bundle.get("weekly_series", [])))
        zf.writestr("apix_monthly_series.csv", records_to_csv_bytes(bundle.get("monthly_series", [])))
        zf.writestr("apix_route_indices.csv", records_to_csv_bytes(bundle.get("route_ranking", [])))
        zf.writestr("basket_FY2025-26_weights.csv", records_to_csv_bytes(bundle.get("basket", [])))
        zf.writestr("lead_time_summary.csv", records_to_csv_bytes(bundle.get("lead_time_summary", [])))

        mospi_table = bundle.get("backtest", {}).get("mospi_benchmark", {}).get("comparison_table", [])
        zf.writestr("mospi_backtest_comparison.csv", records_to_csv_bytes(mospi_table))

        manifest = {
            "release_generated_at_utc": bundle.get("generated_at_utc"),
            "metadata": bundle.get("metadata", {}),
            "quality_report": bundle.get("quality_report", {}),
            "known_answer_tests": bundle.get("backtest", {}).get("known_answer_tests", {}),
            "replay_test": bundle.get("backtest", {}).get("replay_test", {}),
        }
        zf.writestr("quality_and_methodology.json", json.dumps(manifest, indent=2, default=str))

    buf.seek(0)
    return buf.read()
