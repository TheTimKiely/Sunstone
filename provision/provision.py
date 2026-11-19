"""Generate a bounded batch using Python cloud SDKs. No PowerShell required."""

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

ROOT = Path(__file__).resolve().parent
TERRAFORM_ROOT = Path(os.environ.get("TERRAFORM_ROOT"))


def sample_count(value):
    number = int(value)
    if not 1 <= number <= 20:
        raise argparse.ArgumentTypeError("count must be between 1 and 20")
    return number


def load_outputs(filename=None):
    if filename:
        with open(filename, encoding="utf-8-sig") as source:
            lab = json.load(source)
    else:
        local = TERRAFORM_ROOT / "tools" / ("terraform.exe" if os.name == "nt" else "terraform")
        terraform = str(local) if local.is_file() else shutil.which("terraform")
        if not terraform:
            raise RuntimeError("Install Terraform or pass --outputs lab-output.json.")
        result = subprocess.run(
            [terraform, "output", "-json", "lab"],
            cwd=ROOT,
            check=True,
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        lab = json.loads(result.stdout)
    for key in (
        "aws_region",
        "aws_tables",
        "aws_queue_url",
        "gcp_project",
        "gcp_bucket",
        "gcp_topic",
    ):
        if not lab.get(key):
            raise ValueError(f"Missing Terraform output: {key}")
    for team in ("analytics", "platform"):
        if not lab["aws_tables"].get(team):
            raise ValueError(f"Missing AWS table for {team}")
    return lab


def generate(lab, count, profile=None):
    # Lazy imports let --help and --dry-run work without SDK installation.
    import boto3
    from botocore.config import Config
    from google.cloud import bigquery, pubsub_v1, storage

    session = boto3.Session(profile_name=profile, region_name=lab["aws_region"])
    config = Config(
        connect_timeout=10, read_timeout=30, retries={"mode": "standard", "total_max_attempts": 3}
    )
    dynamodb = session.client("dynamodb", config=config)
    sqs = session.client("sqs", config=config)
    s3 = session.client("s3", config=config) if lab.get("aws_bucket") else None
    bucket = storage.Client(project=lab["gcp_project"]).bucket(lab["gcp_bucket"])
    publisher = pubsub_v1.PublisherClient()
    topic = publisher.topic_path(lab["gcp_project"], lab["gcp_topic"])
    query_client = bigquery.Client(project=lab["gcp_project"])
    azure = None
    if lab.get("azure_storage_account"):
        from azure.identity import AzureCliCredential
        from azure.storage.blob import BlobServiceClient

        azure = BlobServiceClient(
            account_url=f"https://{lab['azure_storage_account']}.blob.core.windows.net",
            credential=AzureCliCredential(),
        )

    payload = b"x" * 65536
    for i in range(1, count + 1):
        for team in ("analytics", "platform"):
            dynamodb.put_item(
                TableName=lab["aws_tables"][team],
                Item={"id": {"S": f"sample-{i}"}, "team": {"S": team}, "value": {"N": str(i)}},
            )
        sqs.send_message(QueueUrl=lab["aws_queue_url"], MessageBody=f"finops-sample-{i}")
        key = f"samples/sample-{i}.txt"
        blob = bucket.blob(key)
        blob.upload_from_string(payload, content_type="text/plain", timeout=30)
        blob.download_as_bytes(timeout=30)
        publisher.publish(topic, f"finops-sample-{i}".encode()).result(timeout=60)
        if s3:
            s3.put_object(Bucket=lab["aws_bucket"], Key=key, Body=payload)
            s3.head_object(Bucket=lab["aws_bucket"], Key=key)
        if azure:
            azure_blob = azure.get_blob_client(container="lab", blob=f"sample-{i}.txt")
            azure_blob.upload_blob(payload, overwrite=True, timeout=30)
            azure_blob.get_blob_properties(timeout=30)
        print(f"Completed sample {i}/{count}.", flush=True)
        time.sleep(1)

    query_client.query(
        "SELECT SUM(x) AS sample_total FROM UNNEST(GENERATE_ARRAY(1, 1000)) AS x",
        location="US",
        job_config=bigquery.QueryJobConfig(maximum_bytes_billed=10_000_000),
    ).result(timeout=60)
    publisher.stop()
    print("Batch complete. Billing exports may take 24-48 hours to reflect usage.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--count", type=sample_count, default=5, help="samples, 1-20 (default: 5)")
    parser.add_argument(
        "--aws-profile", help="AWS credentials profile; otherwise uses AWS_PROFILE/default"
    )
    parser.add_argument("--outputs", type=Path, help="JSON from: terraform output -json lab")
    parser.add_argument(
        "--dry-run", action="store_true", help="show batch size without calling cloud APIs"
    )
    args = parser.parse_args()
    try:
        lab = load_outputs(args.outputs)
        if args.dry_run:
            print(
                f"Preview: {args.count} samples; {args.count * 2} DynamoDB writes; "
                f"{args.count} SQS sends; {args.count} GCP uploads, reads and publishes; "
                "one capped BigQuery query."
            )
            print(
                f"Optional S3: {bool(lab.get('aws_bucket'))}; "
                f"optional Azure Blob: {bool(lab.get('azure_storage_account'))}."
            )
            print(
                "No cloud SDK calls made. Preview does not verify credentials or free-tier eligibility."
            )
        else:
            generate(lab, args.count, args.aws_profile)
    except Exception as exc:  # noqa: BLE001 - printed; the script exits with 1
        print(f"Stopped: {exc}", file=sys.stderr)
        print(
            "Earlier operations may have completed. Check access and dependencies before retrying.",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    main()
