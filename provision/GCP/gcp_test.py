from google.cloud import bigquery

PROJECT = "your-gcp-project-id"
DATASET = "finops_billing_bf733dab"

client = bigquery.Client(project=PROJECT)

dataset_id = f"{PROJECT}.{DATASET}"

dataset = client.get_dataset(dataset_id)

print(f"Dataset: {dataset.full_dataset_id}")
print(f"Location: {dataset.location}")

tables = list(client.list_tables(dataset_id))

print(f"Number of tables: {len(tables)}")

for table in tables:
    print(f"  {table.table_id} ({table.table_type})")
