import json
import subprocess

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
