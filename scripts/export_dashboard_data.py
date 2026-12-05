"""
Exports key analytical query results to CSV files for use in Tableau.
Run after any staging data changes to refresh the dashboard's source files.
"""

import sqlite3
import os
import pandas as pd

DB_PATH = "data/energy_analytics.db"
OUTPUT_DIR = "dashboards/data"

QUERIES = {

    "fueltype_carbon_intensity_ranking": "sql/fueltype_carbon_intensity_ranking.sql",
    "carbon_intensity_by_hour_nsw1": "sql/carbon_intensity_by_hour_nsw1.sql",
    "demand_carbon_correlation": "sql/demand_carbon_correlation.sql",
    "demand_correlation": "sql/demand_correlation.sql",
    "lowest_carbon_windows_per_region": "sql/lowest_carbon_windows_per_region.sql",

}


def export_all():
    os.makedirs(OUTPUT_DIR, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)

    for name, sql_file in QUERIES.items():
        with open(sql_file, "r") as f:
            query = f.read()
        df = pd.read_sql_query(query, conn)
        out_path = f"{OUTPUT_DIR}/{name}.csv"
        df.to_csv(out_path, index=False)
        print(f"Exported {len(df)} rows -> {out_path}")

    conn.close()


if __name__ == "__main__":
    export_all()