"""Create a small synthetic FOCUS billing database for trying out the MCP server.

Use it before your real data is wired up, or to test changes safely. It writes
sample_data/sunstone_sample.duckdb (next to this script) with one table,
focus_costs: 60 days of daily charges for six AWS and Google Cloud services.

Two things are planted for the tools to find:
- Amazon Bedrock usage jumps to four times normal for three days, ten days ago.
- Two services carry no owner tag, for the ownership classifier in phase 4.

Every row is marked synthetic (Tags['synthetic'] = 'true', x_DataOrigin = 'synthetic').

    python mcp_server/create_sample_focus_database.py
"""

from __future__ import annotations

import datetime as dt
import logging
from pathlib import Path

import duckdb

SAMPLE_DATABASE_PATH = Path(__file__).resolve().parent / "sample_data" / "sunstone_sample.duckdb"
DAYS_OF_HISTORY = 60
BEDROCK_SPIKE_DAYS_AGO = 10
BEDROCK_SPIKE_LENGTH_DAYS = 3
BEDROCK_SPIKE_MULTIPLIER = 4.0

logger = logging.getLogger("sunstone.sample_data")

# provider, billing account, sub-account id, sub-account name, service, category, region,
# SKU, consumed unit, list unit price (USD), typical daily quantity, owner tag, AI use case tag
SAMPLE_SERVICES = [
    (
        "AWS",
        "111111111111",
        "222222222222",
        "sunstone-dev",
        "Amazon EC2",
        "Compute",
        "us-east-1",
        "EC2-t3.medium",
        "Hours",
        0.0416,
        48,
        "platform",
        None,
    ),
    (
        "AWS",
        "111111111111",
        "222222222222",
        "sunstone-dev",
        "Amazon S3",
        "Storage",
        "us-east-1",
        "S3-Standard-Storage",
        "GB-Mo",
        0.023 / 30,
        400,
        None,
        None,
    ),
    (
        "AWS",
        "111111111111",
        "333333333333",
        "sunstone-ai",
        "Amazon Bedrock",
        "AI and Machine Learning",
        "us-east-1",
        "Bedrock-InputTokens",
        "1K tokens",
        0.003,
        900,
        "ai-lab",
        "invoice-extraction",
    ),
    (
        "Google Cloud",
        "01ABCD-234567-89EFGH",
        "sunstone-analytics",
        "sunstone-analytics",
        "Compute Engine",
        "Compute",
        "us-central1",
        "E2-Standard-2",
        "Hours",
        0.067,
        24,
        "analytics",
        None,
    ),
    (
        "Google Cloud",
        "01ABCD-234567-89EFGH",
        "sunstone-analytics",
        "sunstone-analytics",
        "Cloud Storage",
        "Storage",
        "us-central1",
        "Standard-Storage",
        "GB-Mo",
        0.020 / 30,
        250,
        None,
        None,
    ),
    (
        "Google Cloud",
        "01ABCD-234567-89EFGH",
        "sunstone-ai",
        "sunstone-ai",
        "Vertex AI",
        "AI and Machine Learning",
        "us-central1",
        "Gemini-Input",
        "1K tokens",
        0.00125,
        1500,
        "ai-lab",
        "cost-question-answering",
    ),
]

CREATE_FOCUS_COSTS_SQL = """
CREATE OR REPLACE TABLE focus_costs AS
WITH days AS (
    SELECT CAST($first_day AS DATE) + CAST(day_number AS INTEGER) AS charge_date
    FROM range($days_of_history) AS day_numbers(day_number)
),
daily_usage AS (
    SELECT
        services.*,
        days.charge_date,
        services.typical_daily_quantity
            -- weekends are quieter for compute
            * CASE WHEN services.service_category = 'Compute' AND dayofweek(days.charge_date) IN (0, 6)
                   THEN 0.7 ELSE 1.0 END
            -- deterministic noise of plus or minus 10 percent
            * (0.9 + (hash(days.charge_date, services.service_name) % 1000) / 5000.0)
            -- the planted Bedrock spike
            * CASE WHEN services.service_name = 'Amazon Bedrock'
                        AND days.charge_date >= CAST($spike_start AS DATE)
                        AND days.charge_date < CAST($spike_start AS DATE) + $spike_length
                   THEN $spike_multiplier ELSE 1.0 END
            AS consumed_quantity
    FROM sample_services AS services
    CROSS JOIN days
)
SELECT
    billing_account_id                                    AS BillingAccountId,
    provider_name || ' sample billing account'            AS BillingAccountName,
    sub_account_id                                        AS SubAccountId,
    sub_account_name                                      AS SubAccountName,
    CAST(date_trunc('month', charge_date) AS TIMESTAMP)   AS BillingPeriodStart,
    CAST(date_trunc('month', charge_date) + INTERVAL 1 MONTH AS TIMESTAMP) AS BillingPeriodEnd,
    CAST(charge_date AS TIMESTAMP)                        AS ChargePeriodStart,
    CAST(charge_date AS TIMESTAMP) + INTERVAL 1 DAY       AS ChargePeriodEnd,
    provider_name                                         AS ProviderName,
    service_name                                          AS ServiceName,
    service_category                                      AS ServiceCategory,
    region_id                                             AS RegionId,
    sub_account_name || '/' || lower(replace(service_name, ' ', '-')) AS ResourceId,
    sku_id                                                AS SkuId,
    'Usage'                                               AS ChargeCategory,
    service_name || ' usage (' || consumed_unit || ')'    AS ChargeDescription,
    round(consumed_quantity * list_unit_price, 6)         AS ListCost,
    round(consumed_quantity * list_unit_price, 6)         AS BilledCost,
    round(consumed_quantity * list_unit_price, 6)         AS EffectiveCost,
    'USD'                                                 AS BillingCurrency,
    round(consumed_quantity, 3)                           AS ConsumedQuantity,
    consumed_unit                                         AS ConsumedUnit,
    CASE WHEN owner IS NULL
         THEN MAP {'synthetic': 'true'}
         ELSE MAP {'synthetic': 'true', 'owner': owner, 'ai_use_case': coalesce(ai_use_case, '')}
    END                                                   AS Tags,
    'synthetic'                                           AS x_DataOrigin
FROM daily_usage
"""


def create_sample_focus_database(database_path: Path = SAMPLE_DATABASE_PATH) -> Path:
    today = dt.date.today()
    first_day = today - dt.timedelta(days=DAYS_OF_HISTORY)
    spike_start = today - dt.timedelta(days=BEDROCK_SPIKE_DAYS_AGO)
    database_path.parent.mkdir(parents=True, exist_ok=True)

    logger.info("Writing synthetic FOCUS data for %s to %s to %s", first_day, today, database_path)
    with duckdb.connect(str(database_path)) as connection:
        connection.execute(
            """
            CREATE OR REPLACE TEMP TABLE sample_services (
                provider_name VARCHAR, billing_account_id VARCHAR, sub_account_id VARCHAR,
                sub_account_name VARCHAR, service_name VARCHAR, service_category VARCHAR,
                region_id VARCHAR, sku_id VARCHAR, consumed_unit VARCHAR, list_unit_price DOUBLE,
                typical_daily_quantity DOUBLE, owner VARCHAR, ai_use_case VARCHAR
            )
            """
        )
        connection.executemany(
            "INSERT INTO sample_services VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            SAMPLE_SERVICES,
        )
        connection.execute(
            CREATE_FOCUS_COSTS_SQL,
            {
                "first_day": first_day,
                "days_of_history": DAYS_OF_HISTORY,
                "spike_start": spike_start,
                "spike_length": BEDROCK_SPIKE_LENGTH_DAYS,
                "spike_multiplier": BEDROCK_SPIKE_MULTIPLIER,
            },
        )
        row_count, total_cost = connection.execute(
            "SELECT count(*), round(sum(EffectiveCost), 2) FROM focus_costs"
        ).fetchone()

    logger.info(
        "Wrote table focus_costs: %d rows, $%.2f total EffectiveCost, file size %d bytes, "
        "Bedrock spike planted from %s for %d days",
        row_count,
        total_cost,
        database_path.stat().st_size,
        spike_start,
        BEDROCK_SPIKE_LENGTH_DAYS,
    )
    return database_path


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    create_sample_focus_database()
