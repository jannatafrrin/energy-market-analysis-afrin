"""
Demand pipeline: pulls raw AEMO/OpenNEM demand data,
resamples to 30-min, saves to raw CSVs.
"""

from datetime import datetime, timedelta
import os
import pandas as pd
from openelectricity import OEClient
from openelectricity.types import MarketMetric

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
    
    response = client.get_market(
        network_code="NEM",
        metrics=[MarketMetric.DEMAND],
        interval="5m",
        date_start=chunk_start,
        date_end=chunk_end,
        primary_grouping="network_region",
    )

    for metric_series in response.data:
        for series in metric_series.results:
            metric, region = series.name.split("_", 1)
            if region not in ("NSW1", "SA1"):
                continue
            for point in series.data:
                        dt, value = point.root
                        rows.append({
                            "interval": dt,
                            "region": region,
                            "demand": value,
                })
    chunk_start = chunk_end 

df = pd.DataFrame(rows)

df_resampled = (
    df
    .set_index("interval")
    .groupby(["region"])
    .resample("30min")
    .agg({"demand": "mean"})
    .reset_index()
)

print(df_resampled.shape)
print(df_resampled.head(10))

os.makedirs("data/raw", exist_ok=True)

for region in ("NSW1", "SA1"):
    out_path = f"data/raw/{region.lower()}_demand_60days.csv"
    df_resampled[df_resampled["region"] == region].to_csv(out_path, index=False)
    print(f"Saved {out_path}")