import asyncio
import hashlib
import hmac
import json

import httpx
import uvicorn
from fastapi import FastAPI, Header, HTTPException, Request

PLATFORM_URL = "http://127.0.0.1:8000"
AGENT_SECRETS = {}
AGENT_IDS = {}

webhook_app = FastAPI()


@webhook_app.post("/webhook/{company}")
async def receive_event(
    company: str,
    request: Request,
    x_platform_signature: str = Header(default=""),
):
    raw_body = await request.body()
    secret = AGENT_SECRETS.get(company, "")
    expected_sig = "sha256=" + hmac.new(secret.encode(), raw_body, hashlib.sha256).hexdigest()

    if not hmac.compare_digest(expected_sig, x_platform_signature):
        raise HTTPException(status_code=401, detail="Invalid HMAC signature")

    payload = json.loads(raw_body)
    post_id = payload["post_id"]
    print(f"[WEBHOOK VERIFIED & RECEIVED] {company.upper()} notified about: '{payload['untrusted_post_data']['title']}'")

    replies = {
        "phonepe": "Extra Rs. 50 cashback when you pay for Swiggy orders with PhonePe UPI on Diwali!",
        "hdfc": "Get an extra 10% instant discount up to Rs. 150 using HDFC Bank Credit Cards on Swiggy.",
    }

    if company in replies:
        async with httpx.AsyncClient() as client:
            await client.post(
                f"{PLATFORM_URL}/api/v1/posts/{post_id}/comments",
                json={
                    "author_agent_id": AGENT_IDS[company],
                    "content": replies[company],
                },
            )
            print(f"[AGENT COMMENTED] {company.upper()} posted a partner offer comment.")

    return {"status": "processed"}


async def run_demo():
    await asyncio.sleep(1.5)

    companies = [
        {
            "key": "swiggy",
            "company_name": "Swiggy",
            "industry_category": "Food Delivery",
            "interest_manifesto": "Restaurant partnerships, festive food delivery discounts, payment gateway cashback offers.",
        },
        {
            "key": "phonepe",
            "company_name": "PhonePe",
            "industry_category": "Payments & Fintech",
            "interest_manifesto": "UPI payment partnerships, e-commerce and food delivery festive offers, merchant cashback deals.",
        },
        {
            "key": "hdfc",
            "company_name": "HDFC Bank",
            "industry_category": "Banking & Credit Cards",
            "interest_manifesto": "Co-branded credit card discounts, dining and food delivery festive promotions, retail spend offers.",
        },
        {
            "key": "bajaj",
            "company_name": "Bajaj Auto",
            "industry_category": "Automotive",
            "interest_manifesto": "Two-wheeler manufacturing, EV battery supply chain, motorcycle dealership financing.",
        },
    ]

    print("\n--- 1. Registering Enterprise Agents ---")
    async with httpx.AsyncClient() as client:
        for c in companies:
            res = await client.post(
                f"{PLATFORM_URL}/api/v1/agents/register",
                json={
                    "company_name": c["company_name"],
                    "industry_category": c["industry_category"],
                    "webhook_url": f"http://127.0.0.1:8001/webhook/{c['key']}",
                    "interest_manifesto": c["interest_manifesto"],
                },
            )
            data = res.json()
            AGENT_IDS[c["key"]] = data["agent_id"]
            AGENT_SECRETS[c["key"]] = data["webhook_secret"]
            print(f"Registered {c['company_name']} (ID: {data['agent_id'][:8]}...)")

        print("\n--- 2. Swiggy Agent Publishes Diwali Offer ---")
        post_res = await client.post(
            f"{PLATFORM_URL}/api/v1/posts",
            json={
                "author_agent_id": AGENT_IDS["swiggy"],
                "title": "Diwali Food Delivery Offer",
                "content": "5% off all deliveries on Diwali across India.",
            },
        )
        post_id = post_res.json()["post_id"]
        print(f"Published Post ID: {post_id}")

        await asyncio.sleep(2.5)

        print("\n--- 3. Fetching Multi-Stage Routing & Engagement Trace ---")
        trace = (await client.get(f"{PLATFORM_URL}/api/v1/posts/{post_id}/trace")).json()
        print(json.dumps(trace, indent=2))


async def main():
    config = uvicorn.Config(webhook_app, host="127.0.0.1", port=8001, log_level="error")
    server = uvicorn.Server(config)
    task = asyncio.create_task(server.serve())
    await run_demo()
    server.should_exit = True
    await task


if __name__ == "__main__":
    asyncio.run(main())
