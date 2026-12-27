from collections.abc import Mapping
from typing import cast
from uuid import uuid4

import pytest
from pydantic import BaseModel, ValidationError

from ecommerce_agent.agent.models.contracts import ModelRequest, SystemMessage, UserMessage
from ecommerce_agent.commerce.image_proposals import ImageProposalService
from ecommerce_agent.commerce.proposals import CatalogProposalInput, CatalogProposalService
from ecommerce_agent.infrastructure.models.openai_responses_protocol import (
    build_openai_responses_request,
)
from ecommerce_agent.tools.adapters.propose_catalog_change import (
    ProposeCatalogChangeTool,
    ProposedToolInput,
)
from ecommerce_agent.tools.adapters.propose_image_task import ProposeImageTaskTool


def assert_strict_objects(value: object) -> None:
    if isinstance(value, Mapping):
        if value.get("type") == "object":
            assert value.get("additionalProperties") is False
            assert set(value.get("required", ())) == set(value.get("properties", {}))
        for child in value.values():
            assert_strict_objects(child)
    elif isinstance(value, (tuple, list)):
        for child in value:
            assert_strict_objects(child)


def test_proposal_model_tool_has_a_strict_schema_at_every_object() -> None:
    definition = ProposeCatalogChangeTool(cast(CatalogProposalService, None)).definition
    assert_strict_objects(definition.input_schema)


def test_catalog_model_tool_requires_nullable_category_without_changing_old_snapshot() -> None:
    content: dict[str, object] = {
        "name": "模型商品", "description": "说明", "price_minor": 100,
        "currency": "CNY", "images": [],
    }
    raw = {
        "operation": "create",
        "product_id": None,
        "expected_version": None,
        "sku": "MODEL-SKU",
        "content": content,
    }
    with pytest.raises(ValidationError):
        ProposedToolInput.model_validate(raw)

    legacy = CatalogProposalInput.model_validate(raw)
    for category in (None, "digital", "home", "daily", "other"):
        model_input = ProposedToolInput.model_validate(
            {**raw, "content": {**content, "category": category}}
        )
        assert model_input.content is not None
        assert model_input.content.category == category
        if category is None:
            assert model_input.snapshot() == legacy.snapshot()
            assert model_input.fingerprint() == legacy.fingerprint()
    with pytest.raises(ValidationError):
        ProposedToolInput.model_validate(
            {**raw, "content": {**content, "category": "invalid"}}
        )


def test_catalog_proposal_wire_request_keeps_nested_schema_strict() -> None:
    definition = ProposeCatalogChangeTool(cast(CatalogProposalService, None)).definition
    request = ModelRequest(
        messages=(SystemMessage(content="Use tools."), UserMessage(content="Create a product.")),
        tools=(definition,),
    )
    wire = build_openai_responses_request(request, model="test-model", max_output_tokens=100)
    tools = wire["tools"]
    assert isinstance(tools, list) and len(tools) == 1
    assert isinstance(tools[0], dict) and tools[0]["strict"] is True
    assert_strict_objects(tools[0]["parameters"])


def test_image_proposal_tool_schema_requires_every_input() -> None:
    assert_strict_objects(
        ProposeImageTaskTool(cast(ImageProposalService, None)).definition.input_schema
    )


@pytest.mark.parametrize("alt", ["bad\x00alt", "bad\nalt", "bad\u200balt"])
def test_invalid_image_text_is_a_validation_error_instead_of_a_business_exception(alt: str) -> None:
    with pytest.raises(ValidationError):
        CatalogProposalInput.model_validate(
            {
                "operation": "create",
                "sku": "SKU",
                "content": {
                    "name": "name",
                    "description": "description",
                    "price_minor": 10,
                    "currency": "CNY",
                    "images": [{"asset_id": str(uuid4()), "alt": alt}],
                },
            }
        )


@pytest.mark.parametrize("kind", ["catalog", "image", "dispatch"])
def test_public_proposal_bodies_cannot_assign_run_provenance(kind: str) -> None:
    from ecommerce_agent.api.routes.catalog_proposals import ProposeRequest
    from ecommerce_agent.api.routes.dispatch_proposals import SubmitDispatchProposal
    from ecommerce_agent.api.routes.image_jobs import SubmitImageJob
    from ecommerce_agent.media.jobs import ImageJobInput
    from tests.integration.commerce.test_proposals import create_input

    options: dict[str, tuple[type[BaseModel], dict[str, object]]] = {
        "catalog": (ProposeRequest, create_input().model_dump(mode="json")),
        "image": (SubmitImageJob, ImageJobInput(prompt="private").model_dump(mode="json")),
        "dispatch": (
            SubmitDispatchProposal,
            {"order_id": str(uuid4()), "carrier": "carrier", "tracking_number": "tracking"},
        ),
    }
    model, input = options[kind]
    body = {"client_request_id": str(uuid4()), "input": input}
    model.model_validate(body)
    with pytest.raises(ValidationError):
        model.model_validate({**body, "source_run_id": str(uuid4())})
