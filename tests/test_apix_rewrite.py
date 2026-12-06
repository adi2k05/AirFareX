from __future__ import annotations

import pandas as pd
from fastapi.testclient import TestClient

from api.main import app
from src.airfarex.backtest import (
    compare_with_mospi_benchmark,
    run_known_answer_shock_tests,
    run_replay_no_lookahead_test,
)
from src.airfarex.index_engine import compute_apix, load_methodology_pack
from src.airfarex.ingestion import normalize_raw_records
from src.airfarex.quality import clean_and_audit_observations


def test_basket_weights_sum_to_one():
    meth = load_methodology_pack("config/methodology.yaml")
    weights = meth["route_weights"]
    assert len(weights) == 20
    assert abs(sum(weights.values()) - 1.0) < 1e-6


def test_known_answer_shocks():
    meth = load_methodology_pack("config/methodology.yaml")
    res = run_known_answer_shock_tests(meth)
    assert res["flat_test"]["passed"] is True
    assert res["uniform_5pct_test"]["passed"] is True
    assert res["single_route_10pct_test"]["passed"] is True


def test_hygiene_cleaning_and_tax_split_labeling():
    raw = [
        {
            "id": 1,
            "timestamp": "2026-09-10 09:00:00",
            "airline": "indigo",
            "route": "DEL-BOM",
            "advance_window_days": 15,
            "base_fare": 5100.0,
            "taxes_fees": 900.0,
            "total_fare": 6000.0,
            "ota_source": "EaseMyTrip",
            "flight_no": "6E 2011",
        },
        {
            "id": 2,
            "timestamp": "2026-09-10 09:05:00",
            "airline": "VIEW FARES",
            "route": "DEL-BOM",
            "advance_window_days": 15,
            "total_fare": 5500.0,
            "ota_source": "Cleartrip",
        },
        {
            "id": 3,
            "timestamp": "2026-09-10 09:10:00",
            "airline": "IndiGo, Alliance Air",
            "route": "DEL-BOM",
            "advance_window_days": 15,
            "total_fare": 4200.0,
            "ota_source": "Yatra",
        },
        {
            "id": 4,
            "timestamp": "2026-09-10 09:15:00",
            "airline": "IndiGo",
            "route": "DEL-BOM",
            "advance_window_days": 15,
            "total_fare": 4100.0,
            "ota_source": "Ixigo",
            "flight_no": "6E-719-| 6E-6196",
        },
        {
            "id": 5,
            "timestamp": "2026-09-10 09:20:00",
            "airline": "Star Air",
            "route": "HDO-BOM",
            "advance_window_days": 15,
            "total_fare": 3800.0,
            "ota_source": "MakeMyTrip",
        },
    ]
    norm = normalize_raw_records(raw)
    clean_df, item_day_df, report = clean_and_audit_observations(norm)

    assert len(clean_df) == 1
    assert clean_df.iloc[0]["airline"] == "IndiGo"
    assert clean_df.iloc[0]["flight_number"] == "6E-2011"
    assert clean_df.iloc[0]["fare_split_method"] == "estimated_85_15"
    assert report["removed_junk_airline"] == 1
    assert report["removed_multi_airline"] == 1
    assert report["removed_connecting"] == 1
    assert report["removed_alternate_airports"] == 1
    assert len(item_day_df) == 1


def test_replay_no_lookahead_and_mospi_benchmark():
    meth = load_methodology_pack("config/methodology.yaml")
    routes = sorted(meth["route_weights"].keys())
    dates = pd.date_range("2026-09-04", "2026-10-20", freq="D").date

    rows = []
    for d in dates:
        mult = 1.0 if d.month == 9 else 1.084
        for r in routes:
            for win in [1, 7, 15, 30, 45]:
                for k in range(5):
                    rows.append({
                        "collection_date": d,
                        "item_id": f"{r}|{win}|IndiGo|6E-{100+k}|EaseMyTrip",
                        "route": r,
                        "origin": r.split("-")[0],
                        "destination": r.split("-")[1],
                        "advance_days": win,
                        "airline": "IndiGo",
                        "flight_number": f"6E-{100+k}",
                        "source": "EaseMyTrip",
                        "item_price": 5000.0 * mult,
                    })

    item_df = pd.DataFrame(rows)
    replay_res = run_replay_no_lookahead_test(item_df, meth, cutoff_date="2026-10-10")
    assert replay_res["passed"] is True

    apix_out = compute_apix(item_df, meth)
    cmp_res = compare_with_mospi_benchmark(apix_out["monthly"])
    oct_eval = [e for e in cmp_res["evaluations"] if e["month"] == "2026-10"][0]
    assert oct_eval["same_direction"] is True
    assert oct_eval["within_tolerance"] is True


def test_api_health_and_methodology_contract():
    client = TestClient(app)
    r_health = client.get("/api/health")
    assert r_health.status_code == 200
    assert r_health.json()["status"] == "ok"

    r_demo = client.get("/api/v1/keys/demo")
    assert r_demo.status_code == 200
    assert "demo_api_key" in r_demo.json()
