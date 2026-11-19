import json
import random
import subprocess
import uuid
from datetime import datetime, timezone

from google.cloud import bigquery, pubsub_v1, storage

# Read resource names from Terraform state.
lab = json.loads(
    subprocess.check_output(
        ["terraform", "output", "-json", "lab"],
        text=True,
    )
)

project = lab["gcp_project"]
dataset = lab["gcp_billing_dataset"]
bucket_name = lab["gcp_bucket"]
topic_name = lab["gcp_topic"]

print(lab)
