Architecture Overview
Customer Email → API Gateway → Lambda (Bedrock analysis) → SNS (pub/sub notification)

Step 1: Create an SNS Topic
This is the pub/sub pipeline that downstream systems will subscribe to.

Open the SNS console 
Choose Create topic
Select Standard type
Name it customer-email-events
Choose Create topic
Copy the Topic ARN — you'll need it in the Lambda function
Step 2: Create an IAM Role for Lambda
Open the IAM Roles console 
Select AWS service → Lambda → Next
Attach these managed policies:
AWSLambdaBasicExecutionRole
AmazonBedrockFullAccess
AmazonSNSFullAccess
Name the role customer-email-processor-role
Choose Create role
Step 3: Enable a Bedrock Foundation Model
Open the Bedrock Model Access console 
Choose Modify model access
Enable Anthropic Claude 3 Haiku (fast, cost-effective for classification tasks)
Submit and wait for access to be granted (usually instant)
Step 4: Create the Lambda Function
Open the Lambda console 
Choose Author from scratch
Configure:
Function name: customer-email-processor
Runtime: Python 3.12
Execution role: Use existing role → customer-email-processor-role
Choose Create function
In the Code tab, replace the default code with the following:
``` Python  
import json
import boto3
import os
from datetime import datetime

bedrock = boto3.client("bedrock-runtime", region_name="us-east-2")
sns = boto3.client("sns", region_name="us-east-2")

SNS_TOPIC_ARN = os.environ["SNS_TOPIC_ARN"]
MODEL_ID = "anthropic.claude-3-haiku-20240307-v1:0"

SYSTEM_PROMPT = """You are a customer support AI. Analyze the customer email and return a JSON object with exactly these fields:
- request_type: one of [refund, return, complaint, praise, inquiry, cancellation, technical_support, other]
- function_to_call: the backend function name to handle this, e.g. process_refund, initiate_return, escalate_complaint, log_praise, answer_inquiry, cancel_subscription, route_to_tech_support
- urgency: one of [low, medium, high, critical]
- timeline_days: estimated days to resolve as an integer
- summary: one sentence summary of the request
- sentiment: one of [positive, neutral, negative, very_negative]
Respond with valid JSON only, no explanation."""

def lambda_handler(event, context):
    body = json.loads(event.get("body", "{}"))
    email_content = body.get("email_content", "")
    customer_id = body.get("customer_id", "unknown")
    email_subject = body.get("subject", "")

    if not email_content:
        return {
            "statusCode": 400,
            "body": json.dumps({"error": "email_content is required"})
        }

    # Call Bedrock to analyze the email
    bedrock_response = bedrock.invoke_model(
        modelId=MODEL_ID,
        body=json.dumps({
            "anthropic_version": "bedrock-2023-05-31",
            "max_tokens": 512,
            "system": SYSTEM_PROMPT,
            "messages": [
                {
                    "role": "user",
                    "content": f"Subject: {email_subject}\n\n{email_content}"
                }
            ]
        })
    )

    result_text = json.loads(bedrock_response["body"].read())["content"][0]["text"]
    analysis = json.loads(result_text)

    # Build the SNS message payload
    sns_payload = {
        "customer_id": customer_id,
        "subject": email_subject,
        "analysis": analysis,
        "received_at": datetime.utcnow().isoformat(),
        "raw_email_preview": email_content[:200]
    }

    # Publish to SNS with a message attribute for filtering
    sns.publish(
        TopicArn=SNS_TOPIC_ARN,
        Message=json.dumps(sns_payload),
        Subject=f"Customer Request: {analysis.get('request_type', 'unknown')}",
        MessageAttributes={
            "request_type": {
                "DataType": "String",
                "StringValue": analysis.get("request_type", "other")
            },
            "urgency": {
                "DataType": "String",
                "StringValue": analysis.get("urgency", "medium")
            }
        }
    )

    return {
        "statusCode": 200,
        "headers": {"Content-Type": "application/json"},
        "body": json.dumps({
            "customer_id": customer_id,
            "analysis": analysis,
            "message": "Email processed and notification sent"
        })
    }

```
Choose Deploy
Go to the Configuration tab → Environment variables → Edit
Add a variable: Key = SNS_TOPIC_ARN, Value = the ARN you copied in Step 1
Save
Step 5: Create the API Gateway
Open the API Gateway console 
Choose HTTP API → Build
Choose Add integration → Lambda → select customer-email-processor
Name the API customer-email-api → Next
Configure routes:
Method: POST
Resource path: /emails
Keep the default stage ($default) → Next → Create
Copy the Invoke URL shown on the API detail page — this is your endpoint
Step 6: Test the Endpoint
Use this sample curl command to test:
```bash
curl -X POST https://<your-api-id>.execute-api.us-east-2.amazonaws.com/emails \
  -H "Content-Type: application/json" \
  -d '{
    "customer_id": "cust-001",
    "subject": "I need a refund urgently",
    "email_content": "Hi, I ordered a laptop 3 days ago and it arrived completely broken. I need a full refund immediately. This is unacceptable and I am very frustrated."
  }'

```
Response:
``` JSON
{
  "customer_id": "cust-001",
  "analysis": {
    "request_type": "refund",
    "function_to_call": "process_refund",
    "urgency": "high",
    "timeline_days": 2,
    "summary": "Customer received a broken laptop and is requesting an immediate full refund.",
    "sentiment": "very_negative"
  },
  "message": "Email processed and notification sent"
}

```
Step 7: Add SNS Subscribers (optional but recommended)
Back in the SNS console , open customer-email-events and add subscribers:

Email/SMS — alert a support team for urgency=critical requests using subscription filter policies
SQS queue — feed a ticketing or CRM system
Lambda — trigger automated workflows per request_type (e.g. auto-initiate a refund flow)
Use Subscription filter policies on each subscriber so they only receive the message types relevant to them — for example, a refund-processing queue only receives messages where request_type = refund.

What You've Built
Component	Role
API Gateway	HTTPS endpoint to receive email payloads
Lambda	Orchestrates Bedrock call and SNS publish
Amazon Bedrock (Claude 3 Haiku)	Classifies intent, urgency, timeline, function
SNS	Fan-out pub/sub to any number of downstream consumers