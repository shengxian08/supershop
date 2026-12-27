"""Signed JWT -> real composition -> PostgreSQL writes -> existing Agent read tool."""

import json
from uuid import UUID, uuid4

import httpx
import pytest

from ecommerce_agent.infrastructure.database.catalog_access import change_catalog_access
from ecommerce_agent.infrastructure.database.session import (
    DatabaseOptions,
    build_async_engine,
    build_session_factory,
)
from tests.integration.api.test_production_sessions import (
    ProductionHarness,
    answer_response,
    app_lifespan,
    install_remote_stubs,
)
from tests.integration.sessions.test_session_store import seed_owner

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def test_catalog_specifications_save_draft_publish_and_validate_source(
    migrated_postgres_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner = await seed_owner(migrated_postgres_url)
    engine = build_async_engine(DatabaseOptions(url=migrated_postgres_url))
    factory = build_session_factory(engine)
    harness = ProductionHarness(migrated_postgres_url)
    install_remote_stubs(monkeypatch, harness)
    headers = harness.headers(
        tenant_id=owner.tenant_id, customer_id=owner.customer_id, subject=owner.subject
    )
    specifications = {
        "product_type": "headphones",
        "weight_g": 260,
        "battery_hours": 40,
        "material": "ABS",
        "source": "synthetic demo specifications",
    }
    body = {
        "client_request_id": str(uuid4()),
        "sku": "SPEC-EDIT",
        "name": "规格测试耳机",
        "description": "隔离数据库商品",
        "price_minor": 12900,
        "currency": "CNY",
        "specifications": specifications,
    }
    try:
        await change_catalog_access(
            factory,
            tenant_id=owner.tenant_id,
            customer_id=owner.customer_id,
            actor_subject=owner.subject,
            role="catalog_manager",
            is_active=True,
            reason="test",
        )
        app = harness.app()
        async with (
            app_lifespan(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app), base_url="http://test", headers=headers
            ) as client,
        ):
            created = await client.post("/commerce/products", json=body)
            assert created.status_code == 201, created.text
            product = created.json()["product"]
            assert product["specifications"]["weight_g"] == 260
            path = "/commerce/products/" + product["product_id"]
            public = "/storefront/products/" + product["product_id"]
            published = await client.post(
                path + "/publish", json={"client_request_id": str(uuid4()), "expected_version": 1}
            )
            assert published.status_code == 200, published.text
            changed_specs = {
                **specifications,
                "weight_g": 240,
                "battery_hours": 50,
                "material": "铝合金",
            }
            edit_body = {key: value for key, value in body.items() if key != "sku"}
            edit_body.update(
                client_request_id=str(uuid4()), expected_version=2, specifications=changed_specs
            )
            saved = await client.put(path, json=edit_body)
            assert saved.status_code == 200, saved.text
            assert saved.json()["product"]["specifications"]["weight_g"] == 240
            assert (await client.get(public)).json()["specifications"]["weight_g"] == 260
            invalid = {
                **edit_body,
                "client_request_id": str(uuid4()),
                "expected_version": 3,
                "specifications": {"weight_g": 220},
            }
            assert (await client.put(path, json=invalid)).status_code == 422
            invalid["specifications"] = {"weight_g": -1, "source": "test"}
            assert (await client.put(path, json=invalid)).status_code == 422
            final = await client.post(
                path + "/publish", json={"client_request_id": str(uuid4()), "expected_version": 3}
            )
            assert final.status_code == 200, final.text
            visible = (await client.get(public)).json()
            assert visible["specifications"]["weight_g"] == 240
            assert visible["specifications"]["battery_hours"] == 50
            assert visible["specifications"]["material"] == "铝合金"
            assert visible["price_minor"] == 12900
    finally:
        await engine.dispose()


async def test_catalog_http_publishes_to_agent_and_restores_original_receipt_after_restart(
    migrated_postgres_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner = await seed_owner(migrated_postgres_url)
    engine = build_async_engine(DatabaseOptions(url=migrated_postgres_url))
    factory = build_session_factory(engine)
    harness = ProductionHarness(migrated_postgres_url)
    install_remote_stubs(monkeypatch, harness)
    headers = harness.headers(
        tenant_id=owner.tenant_id,
        customer_id=owner.customer_id,
        subject=owner.subject,
    )
    create_body = {
        "client_request_id": str(uuid4()),
        "sku": "HTTP-PRODUCT",
        "name": "真实商品",
        "description": "第一段\r\n第二段",
        "price_minor": 12900,
        "currency": "CNY",
        "category": "home",
    }
    try:
        await change_catalog_access(
            factory,
            tenant_id=owner.tenant_id,
            customer_id=owner.customer_id,
            actor_subject=owner.subject,
            role="catalog_manager",
            is_active=True,
            reason="test provision merchant",
        )
        app = harness.app()
        async with (
            app_lifespan(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app),
                base_url="http://test",
                headers=headers,
            ) as client,
        ):
            assert (await client.get("/commerce/access")).json() == {"role": "catalog_manager"}
            created = await client.post("/commerce/products", json=create_body)
            assert created.status_code == 201, created.text
            assert created.headers["cache-control"] == "no-store"
            original = created.json()
            product = original["product"]
            assert product["status"] == "draft"
            assert product["category"] == "home"
            assert product["description"] == "第一段\n第二段"
            product_id = product["product_id"]
            path = f"/commerce/products/{product_id}"
            storefront_path = f"/storefront/products/{product_id}"
            assert (await client.get(storefront_path)).status_code == 404
            published = await client.post(
                path + "/publish",
                json={
                    "client_request_id": str(uuid4()),
                    "expected_version": 1,
                },
            )
            assert published.status_code == 200, published.text
            assert published.json()["product"]["status"] == "active"
            updated = await client.put(
                path,
                json={
                    "client_request_id": str(uuid4()),
                    "expected_version": 2,
                    "name": "待发布改名",
                    "description": "待发布内容",
                    "price_minor": 15900,
                    "currency": "CNY",
                    "category": "daily",
                },
            )
            assert updated.status_code == 200, updated.text
            assert updated.json()["product"]["has_unpublished_changes"] is True
            assert updated.json()["product"]["category"] == "daily"
            visible = await client.get(storefront_path)
            assert visible.status_code == 200
            assert visible.headers["cache-control"] == "no-store"
            assert visible.json() == {
                "product_id": product_id, "sku": "HTTP-PRODUCT", "name": "真实商品",
                "description": "第一段\n第二段", "price_minor": 12900, "currency": "CNY",
                "category": "home",
                "images": [],
                "specifications": {
                    "product_type": None,
                    "wearing_style": None,
                    "weight_g": None,
                    "battery_hours": None,
                    "noise_cancelling": None,
                    "use_cases": [],
                    "material": None,
                    "dimensions": None,
                    "source": None,
                },
            }
            published_page = await client.get("/storefront/products", params={"query": "真实"})
            assert published_page.status_code == 200
            assert published_page.json()["items"] == [{
                key: value for key, value in visible.json().items()
                if key not in {"description", "specifications"}
            }]
            assert (await client.get("/storefront/products", params={
                "query": "真实", "category": "home",
            })).json()["items"] == published_page.json()["items"]
            assert (await client.get("/storefront/products", params={
                "query": "真实", "category": "daily",
            })).json()["items"] == []
            assert (await client.get("/storefront/products", params={
                "category": "invalid",
            })).status_code == 422
            outsider = harness.headers(tenant_id=uuid4(), customer_id=uuid4(), subject="outsider")
            assert (await client.get("/commerce/access", headers=outsider)).json() == {"role": None}
            assert (await client.get(storefront_path, headers=outsider)).status_code == 404

            # The existing runtime actually invokes the read tool. Only remote model
            # and JWKS responses are simulated; writes, tools and history use PostgreSQL.
            harness.responses.extend(
                [
                    {
                        "object": "response",
                        "status": "completed",
                        "output": [
                            {
                                "type": "function_call",
                                "id": "fc_catalog",
                                "call_id": "call_catalog",
                                "name": "get_product_detail",
                                "status": "completed",
                                "arguments": json.dumps({"product_id": product_id}),
                            }
                        ],
                    },
                    answer_response("商品当前售价为 129 元。"),
                ]
            )
            chat = await client.post(
                "/agent/chat",
                json={
                    "client_request_id": str(uuid4()),
                    "message": f"查看商品 {product_id}",
                },
            )
            assert chat.status_code == 200, chat.text
            model_input = harness.model_inputs[-1]["input"]
            assert isinstance(model_input, list)
            outputs = [x for x in model_input if x.get("type") == "function_call_output"]
            result = json.loads(outputs[0]["output"])
            assert result["status"] == "success"
            assert result["output"]["name"] == "真实商品"
            assert result["output"]["price_minor"] == 12900
            events = await client.get(path + "/audit", params={"limit": 2})
            assert events.status_code == 200, events.text
            page = events.json()
            assert [event["version"] for event in page["items"]] == [3, 2]
            next_page = await client.get(
                path + "/audit",
                params={
                    "limit": 2,
                    "cursor": page["next_cursor"],
                },
            )
            assert [event["version"] for event in next_page.json()["items"]] == [1]
            assert next_page.json()["items"][0]["before"] is None
            assert UUID(next_page.json()["items"][0]["trace_id"]) == UUID(
                created.headers["x-trace-id"]
            )

        # New application/pool; receipt is the original persisted snapshot, not a
        # recomputed view of the later working draft.
        restarted = harness.app()
        async with (
            app_lifespan(restarted),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(restarted),
                base_url="http://test",
                headers=headers,
            ) as client,
        ):
            replay = await client.post("/commerce/products", json=create_body)
            assert replay.status_code == 200, replay.text
            assert replay.json() == {**original, "replayed": True}
            restored = await client.get(path)
            assert restored.json()["name"] == "待发布改名"
            assert restored.json()["version"] == 3
            conflict = await client.post(
                "/commerce/products",
                json={
                    **create_body,
                    "price_minor": 13000,
                },
            )
            assert conflict.status_code == 409
            assert conflict.json()["error"]["code"] == "IDEMPOTENCY_CONFLICT"
            await change_catalog_access(
                factory,
                tenant_id=owner.tenant_id,
                customer_id=owner.customer_id,
                actor_subject=owner.subject,
                role=None,
                is_active=False,
                reason="test revoke before replay",
            )
            assert (await client.post("/commerce/products", json=create_body)).status_code == 403
            assert (await client.get(path)).status_code == 403
            assert (await client.get(path + "/audit")).status_code == 403
    finally:
        await engine.dispose()


async def test_catalog_http_uses_exact_database_grant_not_client_claims(
    migrated_postgres_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner = await seed_owner(migrated_postgres_url)
    foreign = await seed_owner(migrated_postgres_url)
    engine = build_async_engine(DatabaseOptions(url=migrated_postgres_url))
    factory = build_session_factory(engine)
    harness = ProductionHarness(migrated_postgres_url)
    install_remote_stubs(monkeypatch, harness)
    headers = harness.headers(
        tenant_id=owner.tenant_id,
        customer_id=owner.customer_id,
        subject=owner.subject,
    )
    body = {
        "client_request_id": str(uuid4()),
        "sku": "EDITOR-PRODUCT",
        "name": "商品",
        "description": "描述",
        "price_minor": 100,
        "currency": "CNY",
    }
    try:
        for actor, role in [(owner, "catalog_editor"), (foreign, "catalog_manager")]:
            await change_catalog_access(
                factory,
                tenant_id=actor.tenant_id,
                customer_id=actor.customer_id,
                actor_subject=actor.subject,
                role=role,
                is_active=True,
                reason="test roles",
            )
        app = harness.app()
        async with (
            app_lifespan(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app),
                base_url="http://test",
            ) as client,
        ):
            assert (await client.post("/commerce/products", json=body)).status_code == 401
            created = await client.post("/commerce/products", json=body, headers=headers)
            assert created.status_code == 201, created.text
            path = "/commerce/products/" + created.json()["product"]["product_id"]
            for operation in ("publish", "unpublish", "archive"):
                response = await client.post(
                    path + "/" + operation,
                    headers=headers,
                    json={
                        "client_request_id": str(uuid4()),
                        "expected_version": 1,
                    },
                )
                assert response.status_code == 403, response.text
            for claims in (
                dict(tenant_id=owner.tenant_id, customer_id=owner.customer_id, subject="impostor"),
                dict(tenant_id=owner.tenant_id, customer_id=uuid4(), subject=owner.subject),
                dict(
                    tenant_id=foreign.tenant_id,
                    customer_id=owner.customer_id,
                    subject=owner.subject,
                ),
            ):
                response = await client.get(path, headers=harness.headers(**claims))
                assert response.status_code == 403
                assert response.headers["cache-control"] == "no-store"
            foreign_headers = harness.headers(
                tenant_id=foreign.tenant_id,
                customer_id=foreign.customer_id,
                subject=foreign.subject,
            )
            for suffix in ("", "/audit"):
                response = await client.get(path + suffix, headers=foreign_headers)
                assert response.status_code == 404
            listing = await client.get("/commerce/products", headers=foreign_headers)
            assert listing.json()["items"] == []
            injected = await client.post(
                "/commerce/products",
                headers=headers,
                json={
                    **body,
                    "role": "catalog_manager",
                    "tenant_id": str(foreign.tenant_id),
                },
            )
            assert injected.status_code == 422
            assert "EDITOR-PRODUCT" not in injected.text
    finally:
        await engine.dispose()
