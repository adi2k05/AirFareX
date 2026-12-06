# Ethical Data Collection, Provenance & Regulatory Compliance Statement (SIH26056)

## 1. Alignment with MoSPI / NSO Statistical Governance
AirFareX is designed strictly as a statistical price-monitoring prototype for the **Price Statistics Division (PSD), Ministry of Statistics and Programme Implementation (MoSPI)** under Problem Statement **SIH26056**. In accordance with MoSPI's *Expert Group Report on Comprehensive Updation of CPI (Jan 2026)*, domestic airfare quotations are compiled from publicly accessible online travel platforms and airline portals across fixed advance-purchase horizons (`T+1, T+7, T+15, T+21, T+30, T+45`) without accessing authenticated user accounts or private customer data.

## 2. Polite Collection & `robots.txt` Safeguards (Requirement R2)
- **Public Search Pages Only:** Automated extraction targets publicly viewable one-way Economy fare search results. No login credentials, session hijacking, or paid CAPTCHA-solving services are used.
- **Rate Limiting & Pacing:** Collectors enforce randomized inter-request delays (`4s–24s`), bounded concurrency, and automatic backoff upon HTTP `429` or `503` responses to avoid imposing load on origin servers.
- **`robots.txt` & Terms of Service Audit:** Domain crawl rules are checked prior to scheduled collection windows, and responses are cached locally so identical route-window queries are never repeated within the same collection slot.

## 3. Data Provenance & Honest Fare-Breakup Labeling (Requirements R5 & R6)
- **No Synthetic Imputation of Market Prices:** Every fare observation in `clean_observations.parquet` originates from a timestamped collection record; missing cells in the index are imputed strictly at the statistical aggregate level using MoSPI's stratum geometric-mean relative rule and are explicitly flagged (`is_imputed = true`).
- **Transparent Tax-Split Tagging:** Where portals expose itemized base fare and statutory taxes/UDF/ASF in network responses, rows are tagged `fare_split_method = "scraped"`. Where portals display only consolidated total fares, the 85%/15% decomposition is explicitly tagged `fare_split_method = "estimated_85_15"` and never misrepresented as scraped microdata.
- **Vintage Freeze:** Published daily and monthly index values (`status = PUBLISH`) are frozen upon release so historical series cannot be silently altered.
