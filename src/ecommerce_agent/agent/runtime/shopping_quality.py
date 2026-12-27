"""Task-local evidence and prompts for the isolated shopping quality experiment."""

# ruff: noqa: RUF001
import json
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, ConfigDict, ValidationError

from ecommerce_agent.agent.models.contracts import (
    ModelAnswer,
    ModelRequest,
    SystemMessage,
    UserMessage,
)
from ecommerce_agent.agent.runtime.shopping_repair import shopping_json_request

FAILURE_CODE = "SHOPPING_EVIDENCE_VALIDATION"

type FailureCategory = Literal['UNSUPPORTED_FACT', 'HARD_CONSTRAINT_OR_SELECTION']
type Advice = Literal['CITE_VERIFIED_FACTS', 'PRESERVE_HARD_CONSTRAINTS', 'STATE_UNKNOWN']


@dataclass(frozen=True, slots=True)
class EvidenceFailure:
    category: FailureCategory
    eligible_products: int
    available_fields: tuple[str, ...]


class _Reflection(BaseModel):
    model_config = ConfigDict(extra='forbid', frozen=True)
    advice: Advice


ADVICE: dict[Advice, str] = {
    'CITE_VERIFIED_FACTS': '逐件核对事实引用中的商品、字段和当前值，删除无依据的理由。',
    'PRESERVE_HARD_CONSTRAINTS': '逐件检查预算和规格等当前硬条件，并保留已确定的商品指代与位置。',
    'STATE_UNKNOWN': '把缺失规格明确标为未知，避免从用途或名称推断未公开的规格。',
}


def reflector_request(evidence: EvidenceFailure) -> ModelRequest:
    summary = json.dumps({
        'failure': FAILURE_CODE,
        'category': evidence.category,
        'eligible_products': evidence.eligible_products,
        'available_fields': evidence.available_fields,
    })
    return ModelRequest(
        messages=(
            SystemMessage(content=(
                '为一次只读商品推荐的纠错选择一个改进策略。输入是服务端证据摘要。'
                '回答仅为JSON对象 {"advice":"选中的枚举值"}。可选策略：'
                + json.dumps(ADVICE, ensure_ascii=False)
            )),
            UserMessage(content=summary),
        ),
        output_format='json_object',
    )


def validate_reflection(response: ModelAnswer) -> Advice | None:
    if len(response.content) > 128:
        return None
    try:
        return _Reflection.model_validate_json(response.content).advice
    except ValidationError:
        return None


def retry_request(request: ModelRequest, advice: Advice | None = None) -> ModelRequest:
    request = shopping_json_request(request)
    first = request.messages[0]
    assert isinstance(first, SystemMessage)
    feedback = (
        '\n' + FAILURE_CODE + '：上一份答复未通过商品依据校验。'
        '根据本轮已核对的商品事实重新给出最终JSON，只生成回答。'
        '保持已确认的意图、条件与商品指代，省略dialogue或将它设为null。'
    )
    if advice is not None:
        feedback += '\n反思策略 ' + advice + '：' + ADVICE[advice]
    return request.model_copy(update={
        'tools': (),
        'messages': (SystemMessage(content=first.content + feedback), *request.messages[1:]),
    })
