"""
Data pipeline: pulls raw AEMO/OpenNEM data, cleans it,
loads into raw/staging tables.

The API caps 5-minute interval requests at a maximum 8-day range per call
(confirmed via docs.openelectricity.org.au/api-reference/data-limits/).
To pull a longer range, this chunks the full period into <=8-day windows,
making one API call per chunk and combining all results before resampling.
"""

from datetime import datetime, timedelta
import os
import pandas as pd
from openelectricity import OEClient
from openelectricity.types import DataMetric

from dotenv import load_dotenv
load_dotenv()

end_date = datetime(2026, 8, 17)
start_date = end_date - timedelta(days=60)

CHUNK_DAYS = 8  # API's documented maximum range for 5m interval data

rows = []

with OEClient() as client:
    chunk_start = start_date
    while chunk_start < end_date:
        chunk_end = min(chunk_start + timedelta(days=CHUNK_DAYS), end_date)

        print(f"Pulling {chunk_start.date()} to {chunk_end.date()}...")

        response = client.get_network_data(
            network_code="NEM",
            metrics=[DataMetric.POWER, DataMetric.EMISSIONS],
            interval="5m",
            date_start=chunk_start,
            date_end=chunk_end,
            primary_grouping="network_region",
            secondary_grouping="fueltech_group",
        )

        for metric_series in response.data:
            for series in metric_series.results:
                metric_region, fueltech = series.name.split("|", 1)
                metric, region = metric_region.split("_", 1)
                if region not in ("NSW1", "SA1"):
                    continue
                # Collapse battery charging/discharging into one category
                if fueltech.startswith("battery"):
                    fueltech = "battery"
                for point in series.data:
                    dt, value = point.root
                    rows.append({
                        "interval": dt,
                        "region": region,
                        "fueltech": fueltech,
                        "metric": metric,
                        "value": value,
                    })

        chunk_start = chunk_end

df = pd.DataFrame(rows)
df_wide = df.pivot_table(
    index=["interval", "region", "fueltech"],
    columns="metric",
    values="value",
    aggfunc="sum",  # multiple raw rows (e.g. collapsed battery states) sum per interval
).reset_index()

df_resampled = (
    df_wide
    .set_index("interval")
    .groupby(["region", "fueltech"])
    .resample("30min")
    .agg({"power": "mean", "emissions": "sum"})
    .reset_index()
)

print(df_resampled.shape)
print(df_resampled.head(10))

os.makedirs("data/raw", exist_ok=True)

for region in ("NSW1", "SA1"):
    out_path = f"data/raw/{region.lower()}_sample_60day.csv"
    df_resampled[df_resampled["region"] == region].to_csv(out_path, index=False)
    print(f"Saved {out_path}")