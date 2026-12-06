# AirFareX — MoSPI Real-Time Airfare Price Index (APIx)

**Problem Statement:** SIH 2026 · **SIH26056** · Ministry of Statistics and Programme Implementation (MoSPI)

## Overview
AirFareX compiles daily domestic airfare quotations across **20 DGCA-weighted directional corridors** and **6 advance-purchase horizons** (`T+1, T+7, T+15, T+21, T+30, T+45`) to compute a MoSPI CPI 2024 aligned **Airfare Price Index (APIx)** alongside an institutional REST API for NSO and RBI.

## Statistical Methodology
- **Elementary Index:** Matched-Item **Jevons** geometric mean of price relatives (`item = route + advance_days + airline + flight_number + source`), anchored to **4–30 Sep 2026 = 100** (`>= 5` base days per item).
- **Higher-Level Aggregation:** Fixed-weight **Young / Modified Laspeyres** arithmetic mean using frozen **FY 2025-26 DGCA city-pair passenger weights** (`config/basket_FY2025-26.csv`, drop-in replaceable by PSD weights with zero code changes).
- **Dual Headlines:** Publishes **`APIx-21`** (comparable to MoSPI CPI 2024's 21-day domestic advance-purchase design) and **`PS-5 Composite`** across `[1, 7, 15, 30, 45]`.

## Quick Start

```bash
# 1. Install lean dependencies (zero Streamlit overhead)
pip install -r requirements.txt

# 2. Run automated mathematical & hygiene test suite
pytest -v

# 3. Build ZSTD Parquet + pre-computed RAM dashboard bundle from all *airfare_index.db shards or API
python scripts/run_daily_pipeline.py --source sqlite --sqlite-path ..\SIH26

# 4. Run reproducible MoSPI CPI back-test report
python scripts/run_backtest.py

# 5. Start ultra-fast FastAPI server (<15 ms tab responses)
uvicorn api.main:app --host 0.0.0.0 --port 8000
```

Open `http://127.0.0.1:8000` for the dashboard or `http://127.0.0.1:8000/docs` for the interactive NSO/RBI OpenAPI specification.
