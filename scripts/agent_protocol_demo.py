# ruff: noqa: RUF001 -- Chinese demo text and exact UI labels use Chinese punctuation.
"""Actual loopback HTTP/PostgreSQL/MCP demo. Only fixed public portfolio actors/data."""

import asyncio
import json
from contextlib import AsyncExitStack
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import httpx
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

ROOT = Path(__file__).resolve().parents[1]
BASE = "http://127.0.0.1:18202"


async def login(role):
    client = httpx.AsyncClient(base_url=BASE, timeout=30)
    try:
        response = await client.post(
            "/demo/login/" + role,
            data={
                "username": "linxiao" if role == "customer" else "zhouning",
                "password": "demo2026",
            },
            headers={"Origin": BASE},
        )
        assert response.status_code == 303, response.text
        current = (await client.get("/auth/session")).json()
        assert current["authenticated"], current
        client.headers.update({"Origin": BASE, "X-CSRF-Token": current["csrf_token"]})
        return client
    except BaseException:
        await client.aclose()
        raise


async def logout(client):
    try:
        (await client.post("/auth/logout")).raise_for_status()
    finally:
        await client.aclose()


async def task(client, mode, message):
    request_id = str(uuid4())
    body = {"message": message, "client_request_id": request_id}
    if mode is not None:
        body["task_mode"] = mode
    admitted = await client.post("/agent/requests", json=body)
    assert admitted.status_code in {200, 202}, admitted.text
    run = admitted.json()
    assert (await client.get("/agent/requests/" + request_id + "/input")).json().get(
        "task_mode"
    ) == mode
    # Repeating admission does not create a new task or reuse an ID with a different mode.
    repeated = await client.post("/agent/requests", json=body)
    assert repeated.json()["run_id"] == run["run_id"]
    conflict = await client.post(
        "/agent/requests",
        json={**body, "task_mode": "shopping" if mode != "shopping" else "aftersales"},
    )
    assert conflict.status_code == 409
    for _ in range(150):
        response = await client.get("/agent/requests/" + request_id + "/result")
        if response.status_code == 200:
            break
        if response.status_code != 409:
            raise AssertionError(response.text)
        await asyncio.sleep(0.2)
    assert response.status_code == 200, response.text
    final = response.json()
    steps = (await client.get("/commerce/agent-runs/" + run["run_id"] + "/steps")).json()
    return {"request_id": request_id, "admission": run, "result": final, "steps": steps}


async def main():
    output = ROOT / "artifacts/agent-deepening/demo"
    output.mkdir(parents=True, exist_ok=True)
    evidence = {
        "tier": "real-services",
        "model_id": "portfolio-deterministic",
        "model_quality": "unverified",
        "data_classification": "public-synthetic",
        "origin": BASE,
    }
    async with AsyncExitStack() as cleanup:
        customer = await login("customer")
        cleanup.push_async_callback(logout, customer)
        merchant = await login("merchant")
        cleanup.push_async_callback(logout, merchant)
        policy = await merchant.post(
            "/commerce/agent/policies",
            json={
                "policy_key": "agent_demo_returns",
                "title": "公开演示整单申请规则",
                "source": "merchant:public-agent-demo-20261003",
                "text": (
                    "整单申请由人工审核，已发货订单先退货并由商家验收。"
                    "历史订单的政策适用性需要人工核对。"
                ),
                "effective_from": (datetime.now(UTC) - timedelta(minutes=1)).isoformat(),
            },
        )
        assert policy.status_code == 201, policy.text
        evidence["policy"] = policy.json()
        evidence["shopping"] = await task(
            customer, "shopping", "多条件选购：数码，预算500元人民币，比较候选"
        )
        evidence["merchant_ops"] = await task(merchant, "merchant_ops", "为公开演示商品优化文案")
        # Repeated demos use a new explicitly synthetic purchase; never reset existing orders/cases.
        purchase = await task(customer, None, "购买1件青岚降噪耳机")
        receipt = await customer.get(
            "/agent/requests/" + purchase["request_id"] + "/purchase-outcome"
        )
        receipt.raise_for_status()
        order_id = receipt.json()["order_id"]
        assert order_id
        for _ in range(100):
            order_response = await customer.get("/commerce/orders/" + order_id)
            order_response.raise_for_status()
            order = order_response.json()
            if order["status"] == "paid":
                break
            await asyncio.sleep(0.2)
        assert order["status"] == "paid", order
        evidence["fresh_synthetic_order"] = {
            "purchase": purchase,
            "order": order,
            "external_funds": "simulated",
        }
        evidence["aftersales"] = await task(
            customer, "aftersales", "售后申请订单 " + order["order_no"] + "：商品损坏"
        )
        for client, mode in ((customer, "shopping"), (merchant, "merchant_ops")):
            # Independent official protocol transport reuses current cookie/CSRF authorization.
            async with (
                httpx.AsyncClient(
                    headers={
                        **client.headers,
                        "Cookie": "; ".join(k + "=" + v for k, v in client.cookies.items()),
                    },
                    timeout=20,
                ) as wire,
                Client(
                    streamable_http_client(BASE + "/agent-mcp/" + mode + "/mcp", http_client=wire)
                ) as mcp,
            ):
                names = {tool.name for tool in (await mcp.list_tools()).tools}
                assert names and not names.intersection(
                    {"portfolio_buy_now", "confirm_payment", "approve_refund"}
                )
                if mode == "shopping":
                    observed = await mcp.call_tool(
                        "search_products_filtered",
                        {"category": "digital", "currency": "CNY", "available_only": True},
                    )
                    assert not observed.is_error, observed
                evidence["mcp_" + mode] = {"tools": sorted(names)}
        proposals = (
            await customer.get(
                "/commerce/agent-runs/" + evidence["aftersales"]["result"]["run_id"] + "/proposals"
            )
        ).json()["items"]
        proposal = next(p for p in proposals if p["kind"] == "aftersale")
        path = "/commerce/agent/aftersale-proposals/" + proposal["proposal_id"]
        saved = (await customer.get(path)).json()
        assert saved["status"] == "pending" and saved["result"] is None
        wrong = await customer.post(
            path + "/confirm", json={"digest": "0" * 64, "expected_version": 1}
        )
        assert wrong.status_code == 409
        # Discard the successful confirmation response, then recover the committed receipt by GET.
        async with customer.stream(
            "POST", path + "/confirm", json={"digest": saved["digest"], "expected_version": 1}
        ) as committed:
            assert committed.status_code == 200
        recovered = (await customer.get(path)).json()
        repeated = (
            await customer.post(
                path + "/confirm", json={"digest": saved["digest"], "expected_version": 1}
            )
        ).json()
        assert recovered["status"] == "confirmed" and recovered["result"] == repeated["result"]
        evidence["aftersale_receipt_recovery"] = {
            "before": saved,
            "recovered": recovered,
            "repeated": repeated,
        }
        existing = await task(
            customer, "aftersales", "售后申请订单 " + order["order_no"] + "：商品损坏"
        )
        guarded = next(
            b for b in existing["result"]["presentation"]["blocks"] if b["kind"] == "agent_task"
        )
        assert guarded["data"]["outcome"] == "unknown"
        assert not (
            await customer.get(
                "/commerce/agent-runs/" + existing["result"]["run_id"] + "/proposals"
            )
        ).json()["items"]
        evidence["existing_case_guard"] = existing
    (output / "protocol-evidence.json").write_text(
        json.dumps(evidence, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(
        json.dumps(
            {
                "shopping": "passed",
                "merchant_ops": "passed",
                "aftersales": "passed",
                "mcp": "passed",
                "receipt_recovery": "passed",
                "evidence": str(output / "protocol-evidence.json"),
            }
        )
    )


if __name__ == "__main__":
    asyncio.run(main())
