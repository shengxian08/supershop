import json
from typing import Any

import httpx
import pytest

from ecommerce_agent.agent.models.contracts import (
    AssistantToolCallMessage,
    ModelContinuation,
    ModelRequest,
    SystemMessage,
)
from ecommerce_agent.infrastructure.models.openai_responses import (
    DASHSCOPE_BEIJING_ENDPOINT,
    OpenAIResponsesModelProvider,
)
from ecommerce_agent.infrastructure.models.openai_responses_protocol import (
    OPENAI_RESPONSES_CONTINUATION_FORMAT,
)
from ecommerce_agent.tools.contracts import to_mutable_json_object
from tests.agent.runtime.test_shopping_quality import run_recommendation
from tests.infrastructure.models.test_openai_responses import CountingStream, _answer_body, _options


def _without_annotations(node: Any) -> Any:
    if not isinstance(node, dict):
        return node
    cleaned = {key: value for key, value in node.items() if key not in {'description', 'title'}}
    for key, value in cleaned.items():
        if key in {'properties', '$defs', 'definitions'} and isinstance(value, dict):
            cleaned[key] = {name: _without_annotations(schema) for name, schema in value.items()}
        elif key in {'anyOf', 'oneOf', 'allOf'} and isinstance(value, list):
            cleaned[key] = [_without_annotations(schema) for schema in value]
        elif key in {'items', 'additionalProperties'}:
            cleaned[key] = _without_annotations(value)
    return cleaned


def _descriptions(node: Any) -> set[str]:
    if isinstance(node, dict):
        values = {entry for value in node.values() for entry in _descriptions(value)}
        if isinstance(description := node.get('description'), str):
            values.add(description)
        return values
    if isinstance(node, list):
        return {entry for value in node for entry in _descriptions(value)}
    return set()


async def _wire_payloads(
    requests: tuple[ModelRequest, ...], *, compact: bool, dashscope: bool = True,
) -> list[dict[str, Any]]:
    payloads: list[dict[str, Any]] = []

    def respond(request: httpx.Request) -> httpx.Response:
        payloads.append(json.loads(request.content))
        return httpx.Response(200, stream=CountingStream(_answer_body()))

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        provider = OpenAIResponsesModelProvider(client=client, options=_options(
            endpoint=(DASHSCOPE_BEIJING_ENDPOINT if dashscope
                      else 'https://api.openai.com/v1/responses'),
            compact_shopping_payload=compact,
        ))
        for request in requests:
            messages = []
            for message in request.messages:
                if isinstance(message, AssistantToolCallMessage) and not message.continuation:
                    continuation = ModelContinuation(
                        format=OPENAI_RESPONSES_CONTINUATION_FORMAT,
                        items=({
                            'type': 'function_call',
                            'id': 'fc_fixture',
                            'status': 'completed',
                            'call_id': message.request.tool_call_id,
                            'name': message.request.name,
                            'arguments': json.dumps(to_mutable_json_object(
                                message.request.arguments,
                            )),
                        },),
                    )
                    message = message.model_copy(update={'continuation': continuation})
                messages.append(message)
            await provider.generate(request.model_copy(update={'messages': tuple(messages)}))
    return payloads


@pytest.mark.asyncio
async def test_dashscope_shopping_compacts_live_runtime_schemas_only() -> None:
    _, provider, _, _ = await run_recommendation('C')
    baseline = await _wire_payloads(provider.requests, compact=False)
    optimized = await _wire_payloads(provider.requests, compact=True)

    for old, new in zip(baseline[:2], optimized[:2], strict=True):
        assert len(old['tools']) >= 2
        assert new['input'] == old['input']
        assert new['tool_choice'] == old['tool_choice']
        assert [tool['name'] for tool in new['tools']] == [tool['name'] for tool in old['tools']]
        assert [tool['strict'] for tool in new['tools']] == [
            tool['strict'] for tool in old['tools']
        ]
        assert new['instructions'].startswith(old['instructions'])

        original_schema = old['text']['format']['json_schema']['schema']
        new_schema = new['text']['format']['json_schema']['schema']
        assert _without_annotations(new_schema) == _without_annotations(original_schema)
        new_serialized = json.dumps(new, ensure_ascii=False)
        old_serialized = json.dumps(old, ensure_ascii=False)
        assert _descriptions([old['tools'], original_schema]) <= (
            _descriptions([new['tools'], new_schema]) | set(new['instructions'].splitlines())
            | {line.partition(': ')[2] for line in new['instructions'].splitlines()}
        )
        for left, right in zip(old['tools'], new['tools'], strict=True):
            assert left['description'] == right['description']
            assert _without_annotations(left['parameters']) == _without_annotations(
                right['parameters']
            )
        assert len(new_serialized.encode()) < 0.8 * len(old_serialized.encode())

    # The Reflector and its no-tools Actor have their own runtime contracts.
    assert baseline[-2:] == optimized[-2:]


@pytest.mark.asyncio
async def test_non_dashscope_requests_and_non_shopping_scope_keep_original_wire() -> None:
    _, provider, _, _ = await run_recommendation('A')
    shopping = provider.requests[0]
    other = shopping.model_copy(update={
        'messages': (SystemMessage(content='Ordinary scope.'), *shopping.messages[1:]),
    })
    assert await _wire_payloads((shopping,), compact=False, dashscope=False) == (
        await _wire_payloads((shopping,), compact=True, dashscope=False)
    )
    assert await _wire_payloads((other,), compact=False) == (
        await _wire_payloads((other,), compact=True)
    )
