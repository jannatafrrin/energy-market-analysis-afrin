# NEM Carbon Intensity Analytics

An end-to-end SQL/data engineering project analyzing carbon intensity in
Australia's National Electricity Market (NEM), comparing coal-heavy NSW1
against renewables-heavy SA1.

## Business Problem

How can market participants, policymakers, or large energy users track and
reduce carbon intensity in the NEM without increasing system costs?

Carbon intensity varies dramatically by region, hour, and fuel type. This
project identifies which regions and fuel types drive the highest emissions,
when the cleanest dispatch windows occur, and builds the SQL foundation to
support that kind of intervention — giving retailers and policymakers a
data-driven basis for decisions like shifting flexible demand to low-carbon
hours.

**Core questions:**
- How does carbon intensity change over time by NEM region?
- Which fuel types drive carbon intensity spikes?
- Are there system-level patterns (e.g. high demand → higher emissions)?
- Can we identify low-carbon dispatch windows?
- How does aggregation reduce query cost while preserving insight?

## Dataset

- **Source:** [OpenElectricity API](https://openelectricity.org.au/) (formerly
  OpenNEM), via the official `openelectricity` Python client
- **Scope:** NSW1 and SA1 regions, 60 days (2026-06-18 to 2026-08-17),
  30-minute intervals, 9 fuel types (coal, gas, wind, solar, hydro, battery,
  bioenergy, distillate, pumps)
- **Metrics:** POWER (MW), EMISSIONS (tCO2), and DEMAND (MW), pulled at
  5-minute native resolution and resampled to 30-minute (power/demand
  averaged, emissions summed — see rationale in PROJECT_LOG.md)
- **Why NSW1/SA1:** coal-heavy vs. renewables-heavy contrast makes
  comparisons meaningful for the analytical questions this project answers

## Pipeline Architecture

```
Raw data (data_pipeline.py)
    → OpenElectricity API, secondary_grouping=fueltech_group
    → Chunked into 8-day API calls (platform's max range for 5m interval)
    → 5-min → 30-min resample, battery charge/discharge collapsed
    → data/raw/{region}_sample_60day.csv

Raw demand (demand_pipeline.py)
    → OpenElectricity API, get_market(), MarketMetric.DEMAND
    → Chunked into 8-day API calls, same limit as above
    → 5-min → 30-min resample (mean) — avoids a known API aggregation bug
    → data/raw/{region}_demand_60days.csv
        ↓
Staging layer (load_staging.py, load_demand_staging.py)
    → SQLite (data/energy_analytics.db)
    → stg_carbon_intensity: adds carbon_intensity = emissions / (power * 0.5)
      guarded against both NaN (0/0) and inf (nonzero/0) divide cases
    → stg_demand: demand_mw, kept as a separate table (no fueltech dimension)
        ↓
Analysis (run_query.py + sql/*.sql)
    → Documented, reusable .sql files run against the staging tables
        ↓
Dashboard export (export_dashboard_data.py)
    → Query results snapshotted to dashboards/data/*.csv for Tableau
```

Full rationale for every architectural decision — including debugging
detours (API auth issues, the 8-day chunking requirement, a weighted-average
bug, a Tableau/ODBC driver-signing issue) — is logged in `PROJECT_LOG.md`.

## SQL Techniques Used

- `GROUP BY` aggregation across multiple grouping keys (region, fuel type, hour)
- `HAVING` to filter aggregated groups (excluding zero-emission fuel types
  from a "least-dirty" ranking)
- Window functions: `RANK() OVER (PARTITION BY ... ORDER BY ...)` to find
  top/bottom N per region in a single query
- Multi-layer subqueries (up to 3 levels) to sequence aggregation → derived
  calculation → ranking, since each step depends on the previous step's
  fully-resolved result
- Date/time extraction (`strftime`) to find hour-of-day patterns from
  interval timestamps
- `JOIN` with a multi-column `ON` condition (region AND interval), to
  correctly match two separate staging tables without cross-pairing
  unrelated regions at the same timestamp
- Manually implemented the Pearson correlation coefficient formula in SQL
  (SQLite has no built-in `CORR()`), using three layers of nested
  subqueries to sequence aggregation → derived calculation → final ratio

## Key Insights

1. **Coal dominates NSW1's carbon intensity** (0.89 tCO2/MWh average),
   roughly 8x bioenergy and infinitely above zero-emission sources. SA1 has
   no coal in its generation mix at all — its highest emitter is gas
   (0.48 tCO2/MWh). Stable across both the original 1-week sample and the
   full 60-day dataset.
2. **Carbon intensity peaks in the afternoon, not overnight** — NSW1 is
   lowest overnight (~0.34-0.35, hours 01:00-03:00) and peaks around 3pm
   (~0.70-0.71), contrary to a naive "solar lowers midday intensity"
   expectation. Confirmed as moderately demand-driven (see insight 5).
3. **SA1 is dramatically cleaner than NSW1 even at its worst ranked hour** —
   SA1's 3 lowest-carbon hours average 0.071-0.075 tCO2/MWh, versus NSW1's
   0.34-0.35.
4. **A pre-computed per-row ratio (carbon_intensity) is only valid at the
   grain it was calculated at** — an early attempt to average it directly
   across fuel types produced a flat, physically implausible ~0.17 result
   for every hour. Fixed by recalculating from summed totals
   (sum emissions ÷ sum power) rather than averaging pre-computed ratios.
5. **Demand correlates weakly-to-moderately with carbon intensity in both
   regions** — NSW1 r = 0.33, SA1 r = 0.35, validated against 60 days of
   data. An initial 1-week sample suggested a larger gap between regions
   (0.43 vs 0.28), which narrowed substantially with more data — a useful
   reminder that short windows can overstate regional differences.
6. **Aggregation preserves the insight needed while cutting query cost
   substantially.** The staging layer resamples 5-minute readings to
   30-minute (~6x fewer rows before any analysis runs), and each query
   aggregates further — e.g. the hourly pattern query scans 24 summary
   rows per region rather than the ~17,280 raw 5-min readings underlying
   them, while still capturing the exact pattern needed to answer "when is
   carbon intensity lowest." 30-minute granularity was a deliberate choice:
   fine enough to catch real intraday patterns, coarse enough to keep every
   query in this project fast and cheap to run.

## Dashboard

![NEM Carbon Intensity Dashboard](dashboards/screenshots/dashboard.png)

Built in Tableau Desktop from the analytical queries above:
- Demand vs. carbon intensity correlation (NSW1 r = 0.33, SA1 r = 0.35)
- NSW1 carbon intensity by hour of day (afternoon peak)
- Fuel-type carbon intensity comparison across both regions
- Lowest-carbon dispatch windows per region

Data exported via `scripts/export_dashboard_data.py`, connecting Tableau to
CSV snapshots of each query result rather than a live ODBC connection (see
PROJECT_LOG.md for why — a real, documented Mac/Tableau driver-signing
issue, not a workaround of convenience).

## Business Recommendations

- NSW1's overnight hours (01:00-03:00) are the most reliable low-carbon
  dispatch window for shifting flexible demand.
- SA1 offers consistently low-carbon dispatch across nearly all hours,
  making it a stronger candidate for renewable-heavy load-shifting programs.
- The demand-carbon intensity correlation (NSW1 r = 0.33, SA1 r = 0.35)
  supports demand-response programs as a plausible emissions-reduction
  lever in both regions, though the relationship is moderate rather than
  strong in either case — renewable availability likely remains a bigger
  driver of SA1's intensity than demand timing alone.
- NSW1's afternoon intensity peak, now confirmed as moderately
  demand-linked, suggests targeted demand-response programs during
  afternoon hours could meaningfully reduce emissions.

## Repository Structure

```
energy-market-analysis-afrin/
├── PROJECT_LOG.md          # Full decision log + debugging journey
├── README.md
├── data/
│   ├── raw/                # Git-ignored, regenerable via data_pipeline.py
│   ├── sample_data/        # Small committed samples for portfolio visibility
│   └── energy_analytics.db # Git-ignored SQLite database
├── dashboards/
│   ├── data/               # CSV exports feeding the Tableau dashboard
│   └── screenshots/        # Dashboard image for this README
├── python/
│   ├── data_pipeline.py    # API pull, resample, save to raw/
│   └── demand_pipeline.py  # Demand API pull, resample, save to raw/
├── scripts/
│   ├── setup_database.py
│   ├── load_staging.py
│   ├── load_demand_staging.py
│   ├── run_query.py          # Reusable .sql file runner
│   ├── check_carbon_intensity.py
│   └── export_dashboard_data.py
└── sql/
    ├── fueltype_carbon_intensity_ranking.sql
    ├── top_fueltype_per_region.sql
    ├── least_dirty_fueltype_per_region.sql
    ├── carbon_intensity_by_hour_nsw1.sql
    ├── lowest_carbon_windows_per_region.sql
    ├── demand_correlation.sql
    └── demand_carbon_correlation.sql
```

## Next Steps

- Extend to a full 12-month range for seasonal pattern analysis (summer
  peak demand, in particular, is not yet represented in this dataset)
- Explore battery charge/discharge timing against carbon intensity
  (deliberately collapsed into one category for this project — see
  PROJECT_LOG.md)