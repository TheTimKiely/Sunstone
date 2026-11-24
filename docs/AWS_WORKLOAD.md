# Run the AWS customer email workload

The customer email workload is a small AI pipeline in your own AWS account:

```text
customer email → API Gateway → Lambda → Amazon Bedrock (Claude 3 Haiku) → SNS
```

It is set up by hand from
[`src/workloads/Map Customer Email to Function/AWS Impl/`](../src/workloads/Map%20Customer%20Email%20to%20Function/AWS%20Impl/MAP_CUSTOMER_EMAIL_AWS.md).
Each email sent to it is one Lambda run, one Bedrock call and one SNS message. The emails are
synthetic; the AWS usage and charges they create are real, and show up in the AWS FOCUS
export under Amazon Bedrock, AWS Lambda, Amazon API Gateway and Amazon SNS.

## Send one email

```powershell
& 'src\workloads\Map Customer Email to Function\AWS Impl\run.bat'
```

It sends [`sample-email.json`](../src/workloads/Map%20Customer%20Email%20to%20Function/AWS%20Impl/sample-email.json)
and prints Claude's classification: request type, urgency and the backend function to call.

## Generate usage

[`src/workloads/aws/aws_email_workload.py`](../src/workloads/aws/aws_email_workload.py) sends
many emails, chosen at random from 20 synthetic templates in
[`sample_emails.json`](../src/workloads/aws/sample_emails.json): refunds, returns, complaints,
praise, inquiries, cancellations and technical support, short and long.

```powershell
python src/workloads/aws/aws_email_workload.py --count 500             # plan only: nothing is sent
python src/workloads/aws/aws_email_workload.py --count 500 --execute   # send the emails
```

Settings come from the `[aws_workload]` section of `config.toml` (see `config.example.toml`):
`api_url`, the API Gateway endpoint ending in `/emails`, and `monthly_budget_usd`.

| Option | Meaning |
| --- | --- |
| `--count N` | Emails to send, 1 to 500 per run |
| `--execute` | Send them. Without it, the script only shows the plan and its estimated cost |
| `--parallel N` | Emails sent at the same time, 1 to 8 (default 4, about 2 emails a second) |
| `--seed N` | Random seed; the same seed and count send the same emails |

### How spending is kept bounded

- **At most 500 emails per run.**
- **A monthly budget.** Before sending, the script counts the emails it has already sent
  this calendar month (UTC) from its request logs, and refuses a run that would take the
  estimated cost over `monthly_budget_usd`. The estimate is $0.0002 per email, before
  credits: Claude 3 Haiku costs $0.25 per million input tokens and $1.25 per million output
  tokens, and one email is about 220 input and 100 output tokens. At $5.00 a month that
  allows about 25,000 emails.
- **It stops after 3 failures in a row**, rather than paying for calls that fail.

### What it records

Each run writes `data/local/aws-workloads/<run id>/requests.jsonl`, one line per email: when
it was sent, the template, the customer ID, the HTTP status, the latency, and the request type
and urgency Claude returned. Progress and totals go to the console and `logs/sunstone.log`.

## Check the usage before the bill arrives

Amazon Bedrock reports every call to Amazon CloudWatch within minutes: calls
(`Invocations`) and input and output tokens per model. That is AWS's measured
usage, separate from its billing, so it is an independent check of the bill.

```powershell
sunstone usage download aws --dry-run   # list the Bedrock models with metrics
sunstone usage download aws            # this month's hourly totals, into PostgreSQL
```

- The regions to read come from `[aws_usage]` in `config.toml`
  (`regions = ["us-east-2"]`); the AWS profile comes from `[aws]`.
- The profile needs `cloudwatch:ListMetrics` and `cloudwatch:GetMetricData`. Add
  them in IAM; CloudWatch does not support narrowing them to resources, so the
  policy statement uses `"Resource": "*"`.
- Run `sunstone db init` once first: it adds the `sunstone.provider_usage_metric`
  table.
- Each run saves CloudWatch's answers unchanged under
  `data/raw/aws-cloudwatch/<month>/`, with a metadata file, and records
  `api_request`, `file_download` and `file_load` provenance events (`--no-load`
  skips the load).
- A run costs well under a tenth of a cent: CloudWatch charges $0.01 per 1,000
  metrics requested.
- CloudWatch only lists metrics with data in the last two weeks, so for an older
  month a model not used since may be missed; the command warns when that applies.

## See the usage in Sunstone

New usage reaches the AWS FOCUS export 24 to 48 hours later. Then:

```powershell
sunstone billing download aws
sunstone billing check
```

On the dashboard's Billing page, **Usage before credits, by service** shows Amazon Bedrock's
usage cost even when credits bring the billed cost to zero.

The Lambda currently discards the token counts Bedrock returns. Returning them would let the
request log record tokens per email, and with the billing data give the cost per email: the
unit cost FinOps for AI is after. That change is made in the Lambda code in the AWS console.
