"""A malformed structured response must repair the requested contract, not legacy prose."""
import json
from pathlib import Path
from typing import Any

import pytest

from ecommerce_agent.agent.models.contracts import ModelAnswer, SystemMessage
from ecommerce_agent.agent.runtime.shopping_comparisons import verify_shopping_comparison
from tests.agent.runtime.test_comparison_answers_v23 import compare_run
from tests.agent.runtime.test_runtime import options
from tests.agent.runtime.test_structured_comparison_v30 import payload

VISIBLE = json.loads(
    (Path(__file__).parent / 'fixtures/v30_visible_malformed_comparisons.json').read_text(
        encoding='utf-8',
    )
)['answers']


@pytest.mark.asyncio
@pytest.mark.parametrize('malformed', VISIBLE, ids=['visible-draft-1', 'visible-draft-2'])
async def test_visible_invalid_json_keeps_structured_repair_then_delivers(malformed: str) -> None:
    root = payload()
    result, block, provider, tool = await compare_run(
        ModelAnswer(content=malformed),
        ModelAnswer(content=json.dumps(root, ensure_ascii=False)),
        runtime_options=options(max_answer_bytes=16384),
    )
    assert len(provider.requests) == 3 and len(tool.calls) == 1
    current = provider.requests[-1].messages[0]
    previous = provider.requests[-2].messages[0]
    assert isinstance(current, SystemMessage) and isinstance(previous, SystemMessage)
    feedback = current.content.removeprefix(previous.content)
    assert 'comparison.groups' in feedback
    assert 'JSON语法' in feedback
    assert '逐件使用完整名称' not in feedback
    assert '差值每项重复两个完整名称' not in feedback
    assert block.data.comparison_details is not None and not block.data.issues
    assert all(i['reason'] in result.answer for i in root['comparison']['groups'][0]['items'])


@pytest.mark.asyncio
@pytest.mark.parametrize('invalid', ['{}', '{', '{"content":"比较说明"}'])
async def test_missing_shape_also_repairs_requested_comparison_schema(invalid: str) -> None:
    root = payload()
    _, block, provider, tool = await compare_run(
        ModelAnswer(content=invalid), ModelAnswer(content=json.dumps(root, ensure_ascii=False)),
    )
    current = provider.requests[-1].messages[0]
    previous = provider.requests[-2].messages[0]
    assert isinstance(current, SystemMessage) and isinstance(previous, SystemMessage)
    feedback = current.content.removeprefix(previous.content)
    assert 'comparison.groups' in feedback
    assert '差值每项重复两个完整名称' not in feedback
    assert len(provider.requests) == 3 and len(tool.calls) == 1
    assert block.data.comparison_details is not None and not block.data.issues


@pytest.mark.asyncio
async def test_repeated_malformed_answers_do_not_add_another_repair_or_tool() -> None:
    _, block, provider, tool = await compare_run(
        ModelAnswer(content=VISIBLE[0]), ModelAnswer(content=VISIBLE[1]),
        runtime_options=options(max_answer_bytes=16384),
    )
    assert len(provider.requests) == 3 and len(tool.calls) == 1
    assert block.data.comparison_details is None and block.data.issues
    assert any('comparison.groups' in issue for issue in block.data.issues)


def test_present_but_bad_fields_report_safe_schema_locations() -> None:
    root: dict[str, Any] = payload()
    group = root['comparison']['groups'][0]
    root['comparison']['differences'] = group.pop('differences')
    _, block = verify_shopping_comparison(json.dumps(root), (), constraints={})
    assert any('comparison.differences' in issue for issue in block.data.issues)
    assert any('extra_forbidden' in issue for issue in block.data.issues)
