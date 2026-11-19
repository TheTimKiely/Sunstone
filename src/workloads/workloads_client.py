import requests


def aws_client_email():
    """
    curl -X POST https://002fibh7cg.execute-api.us-east-2.amazonaws.com/emails  \
        -H "Content-Type: application/json" \
        -d '{
            "customer_id": "cust-001",
            "subject": "I need a refund urgently",
            "email_content": "Hi, I ordered a laptop 3 days ago and it arrived completely broken. I need a full refund immediately. This is unacceptable and I am very frustrated."
            }'
    """  # noqa: E501 - the sample request is quoted verbatim
    url = "https://002fibh7cg.execute-api.us-east-2.amazonaws.com/emails"
    url = "https://002fibh7cg.execute-api.us-east-2.amazonaws.com/dev/emails"
    payload = {
        "customer_id": "cust-001",
        "subject": "I need a refund urgently",
        "email_content": (
            "Hi, I ordered a laptop 3 days ago and it arrived completely broken. "
            "I need a full refund immediately. This is unacceptable and I am very frustrated."
        ),
    }
    headers = {"Content-Type": "application/json"}

    response = requests.post(url, json=payload, headers=headers, timeout=10)

    # Raise an error if the request failed (status codes 4xx or 5xx)
    response.raise_for_status()

    print("Status Code:", response.status_code)
    print("Response JSON:", response.json())


def main():
    aws_client_email()
    print("Done")


if __name__ == "__main__":
    main()
