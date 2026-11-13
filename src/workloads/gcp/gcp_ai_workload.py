
import json
import os
import random
import subprocess
import uuid
from datetime import datetime, timezone

from google.cloud import bigquery, pubsub_v1, storage



def main():
    config_path = os.path.join('..', '..', 'sunstone', 'config', 'gcp_config.json')
    if not os.path.exists(config_path):
        raise FileNotFoundError(config_path)
    with open(config_path) as f:
        gcp_config = json.load(f)
    project = gcp_config['gcp_project']
    dataset = gcp_config['gcp_billing_dataset']
    bucket_name = gcp_config['gcp_bucket']
    topic_name = gcp_config['gcp_topic']

    run_id = (
        datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        + "-" + uuid.uuid4().hex[:8]
    )

    REQUEST_COUNT = 200
    rng = random.Random(42)

    # Generate synthetic AI request telemetry.
    requests = []

    for i in range(REQUEST_COUNT):
        team = rng.choice(
            ["finance", "legal", "operations"]
        )

        requests.append({
            "run_id": run_id,
            "request_id": f"{run_id}-{i:04d}",
            "event_time": datetime.now(
                timezone.utc
            ).isoformat(),
            "team": team,
            "use_case": "document-processing",
            "input_tokens": rng.randint(500, 2500),
            "output_tokens": rng.randint(100, 700),
            "latency_ms": rng.randint(250, 5000),
            "status": (
                "success" if rng.random() < 0.95
                else "error"
            ),
        })

    # 1. Cloud Storage: write actual data.
    storage_client = storage.Client(project=project)
    bucket = storage_client.bucket(bucket_name)

    blob = bucket.blob(
        f"workload/{run_id}/requests.jsonl"
    )
    blob.metadata = {
        "run_id": run_id,
        "workload": "synthetic-ai",
    }

    payload = "\n".join(
        json.dumps(row) for row in requests
    ) + "\n"

    blob.upload_from_string(
        payload,
        content_type="application/x-ndjson",
    )
    print(f"Storage: uploaded {len(payload)} bytes")

    # 2. Pub/Sub: publish actual messages.
    publisher = pubsub_v1.PublisherClient()
    topic_path = publisher.topic_path(
        project, topic_name
    )

    futures = [
        publisher.publish(
            topic_path,
            json.dumps(row).encode("utf-8"),
            run_id=run_id,
            team=row["team"],
        )
        for row in requests
    ]

    for future in futures:
        future.result(timeout=60)

    print(f"Pub/Sub: published {len(futures)} messages")

    # 3. BigQuery: load and query telemetry.
    bq = bigquery.Client(project=project)
    table_id = f"{project}.{dataset}.lab_requests"

    schema = [
        bigquery.SchemaField("run_id", "STRING"),
        bigquery.SchemaField("request_id", "STRING"),
        bigquery.SchemaField("event_time", "TIMESTAMP"),
        bigquery.SchemaField("team", "STRING"),
        bigquery.SchemaField("use_case", "STRING"),
        bigquery.SchemaField("input_tokens", "INTEGER"),
        bigquery.SchemaField("output_tokens", "INTEGER"),
        bigquery.SchemaField("latency_ms", "INTEGER"),
        bigquery.SchemaField("status", "STRING"),
    ]

    table = bigquery.Table(table_id, schema=schema)
    bq.create_table(table, exists_ok=True)

    job = bq.load_table_from_json(
        requests,
        table_id,
        location="US",
        job_config=bigquery.LoadJobConfig(
            write_disposition="WRITE_APPEND"
        ),
    )
    job.result()

    print(f"BigQuery: loaded {len(requests)} rows")

    # 4. Verify this run's data.
    sql = f"""
    SELECT
        team,
        COUNT(*) AS requests,
        SUM(input_tokens + output_tokens) AS tokens,
        COUNTIF(status = 'success') AS successes
    FROM `{table_id}`
    WHERE run_id = @run_id
    GROUP BY team
    ORDER BY team
    """

    job_config = bigquery.QueryJobConfig(
        query_parameters=[
            bigquery.ScalarQueryParameter(
                "run_id", "STRING", run_id
            )
        ]
    )

    for row in bq.query(
        sql, job_config=job_config, location="US"
    ).result():
        print(
            row.team,
            f"requests={row.requests}",
            f"tokens={row.tokens}",
            f"successes={row.successes}",
        )

    print(f"\nCompleted run: {run_id}")




if __name__ == '__main__':
    main()