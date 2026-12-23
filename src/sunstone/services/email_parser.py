import json
import phonenumbers
from enum import Enum
from dotenv import load_dotenv
from litellm import completion


load_dotenv()

class AgenticCase(Enum):
    LLM_CALL = 1
    CONVERSATION = 2
    RETRIEVAL = 3
    TOOLS = 4
    LOOP = 5


def run_llm_call(email_text, model):
    messages = [
        {
            "role": "system",
            "content": "You are an assistant that summarizes emails."
        },
        {
            "role": "user",
            "content": f"Extract the sender's name and summarize the key requests in this email:\n\n{email_text}"
        }
    ]
    print(f'Sending: {messages}')
    response = completion(
        model=model,
        messages=messages
    )
    print(response['choices'][0]['message']['content'])


def run_conversation(email_text, model):
    messages = [
        {
            "role": "system",
            "content": ("You are an assistant that summarizes and "
                        "answers questions about emails.")
        },
        {"role": "user", "content": "Summarize this email:\n\n" +
                                    email_text}
    ]
    print('MESSAGE 1')
    print(messages)
    response1 = completion(model=model,
                           messages=messages)
    print('RESPONSE 1')
    print(response1["choices"][0]["message"]["content"])
    # "Sender: Alice Johnson. Key requests: reset her account password;
    # verify email on file."
    # Add the model's reply to the conversation and continue
    messages.append({
        "role": "assistant",
        "content": response1["choices"][0]["message"]["content"]
    })
    messages.append({
        "role": "user",
        "content": "Does she mention her preferred contact method?"
    })
    print('MESSAGE 2')
    print(messages)
    response2 = completion(model=model,
                           messages=messages)
    print('RESPONSE 2')
    print(response2["choices"][0]["message"]["content"])


def run_retrieval(email_text, model):
    # Small archive of past support emails
    past_emails = [
        "Ticket #4521: Please reset my password. I cannot log in.",
        "Ticket #4605: Could you verify my email address on file?",
        "Ticket #4710: I need help updating my phone number."
    ]
    # Embedding-based retrieval
    from litellm import embedding, completion
    import numpy as np
    # Cosine similarity scores two embedding vectors from -1 (opposite)
    # to 1 (identical). Higher means the two pieces of text are closer

    # in meaning.
    def cosine_similarity(a, b):
        return np.dot(a, b) / (np.linalg.norm(a) * np.linalg.norm(b))

    corpus_response = embedding(
        model="text-embedding-3-small",
        input=past_emails
    )
    corpus_embeddings = [item["embedding"] for item in
                         corpus_response["data"]]
    query_response = embedding(
        model="text-embedding-3-small",
        input=email_text
    )
    query_embedding = query_response["data"][0]["embedding"]
    scores = [cosine_similarity(query_embedding, e) for e in
              corpus_embeddings]
    retrieved = past_emails[int(np.argmax(scores))]
    # Combine retrieved context with the new email
    messages = [
        {
            "role": "system",
            "content": "You are an assistant that summarizes emails with context."
    },
    {
    "role": "user",
    "content": (f"Email:\n{email_text}\n\n"
                f"Related past email:\n{retrieved}")
    }
    ]
    response = completion(model=model,
                          messages=messages)
    print(response["choices"][0]["message"]["content"])

def run_tools(email_text, model):
    # Define the tool as a Python function
    def normalize_phone(number: str):
        parsed = phonenumbers.parse(number, "US")
        ret_val = phonenumbers.format_number(
            parsed, phonenumbers.PhoneNumberFormat.E164
        )
        print(f"normalize_phone formated {number} as {ret_val}")
        return ret_val

    # Tell the model what the tool is and how to call it
    tools = [
        {
            "type": "function",
            "function": {
                "name": "normalize_phone",
                "description": "Convert a phone number to "
                               "standardized E.164 format",
                "parameters": {
                    "type": "object",
                    "properties": {"number": {"type": "string"}},
                    "required": ["number"]
                }
            }
        }
    ]
    messages = [
        {
            "role": "system",
            "content": "You summarize emails and may call tools when helpful."
        },
        {"role": "user", "content": f"Summarize this email:\n\n{email_text}"}
    ]
    print(f"Message 1:\n{messages}")
    resp = completion(model=model, messages=messages, tools=tools)
    print(f"Response 1:\n{resp}")

    msg = resp["choices"][0]["message"]
    # If the model calls the tool, run it and send back the result
    if "tool_calls" in msg:
        # First, append the assistant's own message (which carries the tool_calls)
        messages.append(msg)
        for call in msg["tool_calls"]:
            if call["function"]["name"] == "normalize_phone":
                args = json.loads(call["function"]["arguments"])
        result = normalize_phone(**args)
        messages.append({
            "role": "tool",
            "tool_call_id": call["id"],
            "name": "normalize_phone",
            "content": json.dumps(result)
        })


    # Continue the conversation until the model produces a final summary
    print(f"Message 2:\n{messages}")
    resp2 = completion(model=model, messages=messages,
                       tools=tools)
    print(f"Response 2")
    print(resp2["choices"][0]["message"]["content"])
    # Example:
    # "Sender: Alice Johnson. Key requests: reset her account password.


    # Preferred contact: +14155559021"


def run_loop(email_text, model):
    messages = [
        {
            "role": "system",
            "content": ("You are an agent that can retrieve past emails, call tools, and summarize.")
        },
        {
            "role": "user",
            "content": f"Summarize this new email:\n\n{email_text}"
        }
    ]
    for step in range(10):  # cap the number of steps
        resp = completion(model="gpt-4o-2024-08-06",
                          messages=messages, tools=tools)
        msg = resp["choices"][0]["message"]
        # If the model requests a tool, run it and append the result
        if "tool_calls" in msg:
            messages.append(msg)  # append the assistant turn with tool_calls
            # (execute retrieval or tool functions here)
            messages.append({
                "role": "tool",
                "tool_call_id": msg["tool_calls"][0]["id"],
                "content": "Tool result goes here"
            })
            continue
        # If the model produces a final answer, stop
        if msg.get("content"):
            print("Final output:", msg["content"])
            break

def main(email_text, agentic_case, model):
    match agentic_case:
        case AgenticCase.LLM_CALL:
            run_llm_call(email_text, model)
        case AgenticCase.CONVERSATION:
            run_conversation(email_text, model)
        case AgenticCase.RETRIEVAL:
            run_retrieval(email_text, model)
        case AgenticCase.TOOLS:
            run_tools(email_text, model)
        case AgenticCase.LOOP:
            run_loop(email_text, model)


if __name__ == '__main__':
    email_text1 = """Return-Path: <crivera@example.net>
Received: from smtp.example.net (smtp.example.net [198.51.100.14])
	
by mx.support.example.org with ESMTPS id 2b86d0e5
	
for <support@support.example.org>; Wed, 16 Dec 2026 14:38:09 -0800
Message-ID: <20261216223805.91af@smtp.example.net>
In-Reply-To: <20261215190210.77d2@support.example.org>
References: <20261215163354.60b8@smtp.example.net>
	
<20261215190210.77d2@support.example.org>
Date: Wed, 16 Dec 2026 14:38:05 -0800
From: "Rivera, Carlos" <crivera@example.net>
To: Support Team <support@support.example.org>
Subject: Re: Password reset request
MIME-Version: 1.0
Content-Type: text/plain; charset="us-ascii"
Content-Transfer-Encoding: 7bit
Hi Dana,
The reset worked and I'm back in, thank you.
One more thing. I changed carriers last week, so the phone number on my
account is out of date. Please update my phone number to (628) 555-0143.
Can you also make sure my login codes get texted to the new number and
not the old one?
A text to the new number is the best way to reach me if you have
questions.
Carlos
--
Carlos Rivera
Facilities Coordinator, Northgate Supply
Office: (415) 555-0100
On Tue, Dec 15, 2026 at 11:02 AM, Support Team wrote:
> Hi Carlos,
>
> I've sent a password reset link to crivera@example.net. It expires in
> 24 hours. Let us know if it doesn't arrive.
>
> Dana Whitfield
> Support Team
>
> On Tue, Dec 15, 2026 at 8:33 AM, Rivera, Carlos wrote:
>> Hello, please reset my password. I'm locked out and I have payroll
>> forms due today. You can call me at (415) 555-0178.
>>
>> Carlos"""
    email_text2 = """Return-Path: <priya.raman@example.co.uk>
Received: from mail.example.co.uk (mail.example.co.uk [203.0.113.40])
	
by mx.support.example.org with ESMTPS id c94e17fa
	
for <support@support.example.org>; Fri, 18 Dec 2026 02:21:36 -0800
Message-ID: <20261218102131.e05b@mail.example.co.uk>
Date: Fri, 18 Dec 2026 10:21:31 +0000
From: Priya Raman <priya.raman@example.co.uk>
To: Support Team <support@support.example.org>
Cc: Marcus Webb <marcus.webb@example.co.uk>
Subject: Marcus Webb's account - a few things before the holidays
MIME-Version: 1.0
Content-Type: text/plain; charset="us-ascii"
Content-Transfer-Encoding: 7bit
Good morning,
I'm writing on behalf of Marcus Webb, our finance director, who is
copied here. He has a few account items he would like sorted out before
the office closes on 23 December:
1. 
Verify which email address is on file for him. It should be
   
marcus.webb@example.co.uk, not his old m.webb address.
2. 
Give me delegate access to his account from 21 December to 4 January.
3. 
Send us a copy of the November invoice.
4. 
Turn off the weekly digest emails.
He also mentioned that the reports page "looked wrong" again on
Thursday. Could you take care of that too?
Please reply by email and don't phone Marcus, as he is travelling.
If something is urgent, you can call me on +44 20 7946 0958.
Kind regards,
Priya Raman
Executive Assistant to Marcus Webb"""
    email_text3 = """Return-Path: <alice.johnson@example.com>
Received: from mail.example.com (mail.example.com [192.0.2.25])
	
by mx.support.example.org with ESMTPS id 7f3a91c2
	
for <support@support.example.org>; Mon, 14 Dec 2026 09:12:47 -0800
Message-ID: <20261214171243.4c1e@mail.example.com>
Date: Mon, 14 Dec 2026 09:12:43 -0800
From: Alice Johnson <alice.johnson@example.com>
To: Support Team <support@support.example.org>
Subject: Still can't log in to my account
MIME-Version: 1.0
Content-Type: text/plain; charset="us-ascii"
Content-Transfer-Encoding: 7bit
Hi,
I still can't log in. I got locked out after a work trip last week, and
the "forgot password" link on the sign-in page never sends me anything.
Could you please reset my account password? While you're in there, could
you also verify the email address you have on file for me? I'm wondering
if the reset messages are going to an old address.
It's easiest to reach me by phone rather than email, since I'm away from
my desk most of the day. Call me at area code 415  then 555 9021 ext. 7.
Thanks,
Alice Johnson
"""
    model = 'gpt-6.1-sol'
    main(email_text3, AgenticCase.TOOLS, model)