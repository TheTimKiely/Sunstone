
"""Legacy aggregated inspection report; its CSV is not an ingestion source.

Use `sunstone billing download-gcp-focus` and `sunstone ingest cost` to retain
provider line items and billing details in PostgreSQL.
"""
from datetime import datetime, timezone
from pathlib import Path
import csv

from google.cloud import bigquery

from dotenv import load_dotenv
load_dotenv()

PROJECT = "your-gcp-project-id"
DATASET = "finops_billing_bf733dab"

client = bigquery.Client(project=PROJECT)

# Discover the detailed billing export table.
tables = [
    table.table_id
    for table in client.list_tables(f"{PROJECT}.{DATASET}")
    if table.table_id.startswith(
        "gcp_billing_export_resource_v1_"
    )
]

if len(tables) != 1:
    raise RuntimeError(
        f"Expected one detailed billing table; found {tables}. "
        "Check whether billing export has started."
    )

table_id = f"{PROJECT}.{DATASET}.{tables[0]}"

sql = f"""
SELECT
  DATE(usage_start_time) AS usage_date,
  service.description AS service,
  currency,
  SUM(
    CAST(cost AS NUMERIC)
    + IFNULL((
        SELECT SUM(CAST(c.amount AS NUMERIC))
        FROM UNNEST(credits) AS c
      ), 0)
  ) AS net_cost,
  MAX(export_time) AS latest_export
FROM `{table_id}`
WHERE
  project.id = @project_id
  AND usage_start_time >=
      TIMESTAMP_SUB(
          CURRENT_TIMESTAMP(), INTERVAL 30 DAY
      )
  AND cost_type = 'regular'
GROUP BY usage_date, service, currency
ORDER BY usage_date DESC, service
"""

config = bigquery.QueryJobConfig(
    query_parameters=[
        bigquery.ScalarQueryParameter(
            "project_id", "STRING", PROJECT
        )
    ]
)

rows = list(
    client.query(
        sql,
        job_config=config,
        location="US"
    ).result()
)

if not rows:
    print("No billing records available yet.")
    raise SystemExit(0)

# Save one snapshot per execution.
timestamp = datetime.now(timezone.utc).strftime(
    "%Y%m%dT%H%M%SZ"
)
output_dir = Path("cost_reports")
output_dir.mkdir(exist_ok=True)

output_file = output_dir / f"gcp_costs_{timestamp}.csv"

columns = [
    "usage_date",
    "service",
    "currency",
    "net_cost",
    "latest_export",
]

with output_file.open(
    "w", newline="", encoding="utf-8"
) as file:
    writer = csv.writer(file)
    writer.writerow(columns)

    for row in rows:
        writer.writerow([row[field] for field in columns])
        print(
            row.usage_date,
            row.service,
            row.currency,
            row.net_cost
        )

print(f"\nSaved: {output_file}")
