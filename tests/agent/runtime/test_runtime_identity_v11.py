# ruff: noqa: RUF001
"""Bounded identity references stay separate from tool evidence and write authority."""

from dataclasses import replace
from uuid import UUID

import pytest

from ecommerce_agent.agent.models.contracts import ModelAnswer, ModelToolCall
from ecommerce_agent.agent.models.interaction import UiContext, UiEntity
from ecommerce_agent.agent.models.references import SessionReferences
from ecommerce_agent.agent.models.scripted import ScriptedModelProvider
from ecommerce_agent.agent.runtime.contracts import AgentRunSuccess
from ecommerce_agent.agent.runtime.interaction import InteractionDecision, product_ordinal_position
from ecommerce_agent.presentation.models import Presentation, ProductDetailBlock
from ecommerce_agent.presentation.task_models import TaskOutcomeBlock
from ecommerce_agent.sessions.reference_projection import project_references
from ecommerce_agent.tools.contracts import JsonValue, ToolCallRequest
from tests.agent.runtime.test_interaction_workflows import StubTool
from tests.agent.runtime.test_runtime import RUN_ID, TOOL_CONTEXT, runtime
from tests.agent.runtime.test_runtime_list_references import saved_recommendations
from tests.agent.runtime.test_shopping_dialogue_v2 import IDS


def detail_output(id_: UUID) -> dict[str, JsonValue]:
    return {
        "product_id": str(id_),
        "sku": "DETAIL",
        "name": f"商品-{id_}",
        "price_minor": 9900,
        "currency": "CNY",
        "available": 4,
        "description": "公开介绍",
    }


async def run_detail(
    message: str,
    *,
    references: SessionReferences,
    previous: Presentation | None = None,
    ui: UiContext | None = None,
    output_id: UUID = IDS[0],
    enabled: bool = True,
) -> tuple[AgentRunSuccess, StubTool]:
    tool = StubTool("get_product_detail", output=detail_output(output_id))
    provider = ScriptedModelProvider(
        [
            ModelToolCall(
                request=ToolCallRequest(
                    tool_call_id="detail",
                    name="get_product_detail",
                    arguments={"product_id": str(IDS[3]), "dialogue": {
                        "intent": "product_detail", "updates": {},
                        "evidence": {"selection": message} if message.startswith("选") else {},
                        **({"selection": "select"} if message.startswith("选") else {}),
                    }},
                )
            ),
            ModelAnswer(content='{"outcome":"unknown","content":"请选择商品"}'),
            ModelAnswer(content='{"outcome":"unknown","content":"请选择商品"}'),
            ModelAnswer(content='{"outcome":"unknown","content":"请选择商品"}'),
        ]
    )
    agent = runtime(provider, tool)
    agent._options = replace(agent._options, shopping_dialogue_v2_enabled=enabled)
    result = await agent.run(
        run_id=RUN_ID,
        user_message=message,
        task_mode="shopping",
        tool_context=TOOL_CONTEXT,
        references=references,
        previous_recommendation=previous,
        ui_context=ui,
    )
    assert isinstance(result, AgentRunSuccess), result
    return result, tool


def task(result: AgentRunSuccess) -> TaskOutcomeBlock:
    assert result.presentation is not None
    return next(b for b in result.presentation.blocks if isinstance(b, TaskOutcomeBlock))


@pytest.mark.parametrize(
    "message",
    [
        "查看第一款或第三款详情",
        "查看第一款或末位那款详情",
        "查看中间或末位那款详情",
    ],
)
def test_multiple_position_candidates_are_ambiguous(message: str) -> None:
    assert product_ordinal_position(message, 3) == (True, None)


@pytest.mark.parametrize(
    ("message", "size", "index"),
    [
        ("首位", 1, 0),
        ("末位", 20, 19),
        ("中间", 3, 1),
        ("最后一款", 3, 2),
        ("中间", 2, None),
        ("末位", 0, None),
        ("末位", 21, None),
        ("第二十一款", 20, None),
        ("第一千款", 20, None),
    ],
)
def test_relative_positions_require_one_bounded_position(
    message: str,
    size: int,
    index: int | None,
) -> None:
    assert product_ordinal_position(message, size) == (True, index)


@pytest.mark.parametrize(
    "message",
    [
        "查看原清单末位那款详情",
        "查看原清单中间那款详情",
        "查看原清单第一款详情",
    ],
)
@pytest.mark.asyncio
async def test_truncated_saved_list_never_resolves_against_current_ui(message: str) -> None:
    result, tool = await run_detail(
        message,
        references=SessionReferences(candidate_product_ids=IDS[:3]),
        previous=saved_recommendations().model_copy(update={"truncated": True}),
        ui=UiContext(
            page="agent", candidates=tuple(UiEntity(kind="product", id=id_) for id_ in IDS[:3])
        ),
    )
    assert not tool.calls
    assert task(result).data.outcome == "needs_input"


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("原清单末位那款，请展开详情", IDS[2]),
        ("原清单中间那款，请展开详情", IDS[1]),
    ],
)
@pytest.mark.asyncio
async def test_relative_reference_survives_a_separate_detail_clause(
    message: str,
    expected: UUID,
) -> None:
    result, tool = await run_detail(
        message,
        references=SessionReferences(candidate_product_ids=(IDS[2], IDS[0])),
        previous=saved_recommendations(),
        output_id=expected,
        ui=UiContext(
            page="agent",
            candidates=tuple(UiEntity(kind="product", id=id_) for id_ in (IDS[2], IDS[0])),
        ),
    )
    assert len(tool.calls) == 1 and tool.calls[0][1]["product_id"] == str(expected)
    assert task(result).data.outcome == "verified"


@pytest.mark.asyncio
async def test_missing_original_list_does_not_fall_back_to_selected_or_focused() -> None:
    result, tool = await run_detail(
        "查看原清单末位那款详情",
        references=SessionReferences(
            candidate_product_ids=IDS[:2],
            selected_product_id=IDS[0],
            focused_product_id=IDS[1],
        ),
        ui=UiContext(page="agent", selection=(UiEntity(kind="product", id=IDS[1]),)),
    )
    assert not tool.calls
    assert task(result).data.outcome == "needs_input"


@pytest.mark.parametrize("output_id", (IDS[0], IDS[1]))
@pytest.mark.asyncio
async def test_explicit_identifier_has_precedence_and_requires_matching_business_result(
    output_id: UUID,
) -> None:
    result, tool = await run_detail(
        f"查看原清单首位商品 {IDS[0]} 的详情",
        references=SessionReferences(candidate_product_ids=(IDS[1], IDS[2])),
        output_id=output_id,
    )
    assert len(tool.calls) == 1 and tool.calls[0][1]["product_id"] == str(IDS[0])
    block = task(result)
    assert block.data.outcome == ("verified" if output_id == IDS[0] else "needs_input")
    if output_id != IDS[0]:
        assert not block.data.facts
        assert result.presentation is not None
        assert not any(isinstance(b, ProductDetailBlock) for b in result.presentation.blocks)
        assert f"商品-{output_id}" not in result.answer


@pytest.mark.parametrize("with_ui", (False, True))
@pytest.mark.asyncio
async def test_choose_a_view_b_and_previous_choice_still_reads_a(with_ui: bool) -> None:
    references = SessionReferences(candidate_product_ids=IDS[:3])
    for message, expected, selected in (
        ("选第一款，查看详情", IDS[0], IDS[0]),
        ("查看第二款详情", IDS[1], IDS[0]),
        ("查看之前选的商品详情", IDS[0], IDS[0]),
    ):
        ui = (
            UiContext(page="agent", selection=(UiEntity(kind="product", id=IDS[1]),))
            if (with_ui and message == "查看之前选的商品详情")
            else None
        )
        result, tool = await run_detail(
            message,
            references=references,
            output_id=expected,
            ui=ui,
        )
        assert tool.calls[0][1]["product_id"] == str(expected)
        references = project_references(references, result.presentation)
        assert references.selected_product_id == selected
        assert references.focused_product_id == expected
    assert task(result).data.selected_product_id is None


@pytest.mark.parametrize("enabled", (False, True))
@pytest.mark.parametrize("condition", ("", "如果退款成功，"))
@pytest.mark.asyncio
async def test_original_rebinding_does_not_change_mutation_turn_targets(
    enabled: bool,
    condition: str,
) -> None:
    result, tool = await run_detail(
        condition + "查看原清单第一款详情，然后把第一款加入购物车",
        references=SessionReferences(candidate_product_ids=(IDS[2], IDS[0])),
        previous=saved_recommendations(),
        output_id=IDS[2],
        enabled=enabled,
    )
    assert len(tool.calls) == 1 and tool.calls[0][1]["product_id"] == str(IDS[2])
    assert result.workflow is not None


@pytest.mark.parametrize(
    "message",
    [
        "查看原清单第一款详情",
        "查看原清单末位那款详情",
    ],
)
def test_read_only_ordinal_support_never_authorizes_a_proposal(message: str) -> None:
    decision = InteractionDecision(
        message,
        "shopping",
        SessionReferences(candidate_product_ids=IDS[:3]),
        read_product_ordinals=True,
    )
    assert not decision.mutations
    with pytest.raises(ValueError, match="本轮没有要求"):
        decision.prepare(
            ToolCallRequest(
                tool_call_id="write",
                name="propose_cart_change",
                arguments={"product_id": str(IDS[0]), "operation": "add", "quantity": 1},
            )
        )


@pytest.mark.parametrize("with_ui", (False, True))
@pytest.mark.parametrize(
    "message",
    [
        "不要看当前清单，请查看原清单第一款详情",
        "不要看当前清单，请查看原推荐第一款详情",
        "刚才比较完了，请查看原清单第一款详情",
        "刚才比较完了，请查看原推荐第一款详情",
        "当前清单是比较结果，请查看原清单第一款详情",
        "查看原清单第一款详情，不要看当前清单",
        "不是当前清单，而是原清单第一款，请展开详情",
        "不要看原清单，请查看当前清单第二款详情",
    ],
)
@pytest.mark.asyncio
async def test_actionable_list_reference_ignores_negated_or_background_scope(
    message: str,
    with_ui: bool,
) -> None:
    displayed = (IDS[2], IDS[0])
    result, tool = await run_detail(
        message,
        references=SessionReferences(candidate_product_ids=displayed),
        previous=saved_recommendations(),
        output_id=IDS[0],
        ui=UiContext(
            page="agent", candidates=tuple(UiEntity(kind="product", id=id_) for id_ in displayed)
        )
        if with_ui
        else None,
    )
    assert len(tool.calls) == 1 and tool.calls[0][1]["product_id"] == str(IDS[0])
    assert task(result).data.outcome == "verified"


@pytest.mark.parametrize("with_ui", (False, True))
@pytest.mark.parametrize(
    "message",
    [
        "查看当前清单和原清单第一款详情",
        "查看原清单或当前清单第一款详情",
        "请查看当前清单，再展示原清单第一款详情",
        "请查看原清单，再展示当前清单第一款详情",
        "查看原清单末位两款的详情",
        "查看原清单中间两款的详情",
        "查看原清单末位的那三件详情",
        "查看原清单中间那几款详情",
        "查看原清单最后两款详情",
        "查看原清单最后2款详情",
    ],
)
@pytest.mark.asyncio
async def test_conflicting_lists_or_plural_relative_targets_do_not_certify_one_product(
    message: str,
    with_ui: bool,
) -> None:
    displayed = (IDS[2], IDS[0])
    result, tool = await run_detail(
        message,
        references=SessionReferences(candidate_product_ids=displayed),
        previous=saved_recommendations(),
        output_id=IDS[2],
        ui=UiContext(
            page="agent", candidates=tuple(UiEntity(kind="product", id=id_) for id_ in displayed)
        )
        if with_ui
        else None,
    )
    assert not tool.calls
    block = task(result)
    assert block.data.outcome == "needs_input" and not block.data.facts
    assert result.presentation is not None
    assert not any(isinstance(b, ProductDetailBlock) for b in result.presentation.blocks)


@pytest.mark.parametrize(
    "message",
    [
        "查看原清单末位两款的详情",
        "查看原清单中间两款的详情",
        "查看原清单末位的那三件详情",
        "查看原清单中间那几款详情",
        "查看原清单最后两款详情",
        "查看原清单最后2款详情",
    ],
)
def test_plural_relative_position_has_no_single_identity(message: str) -> None:
    assert product_ordinal_position(message, 3) == (True, None)


@pytest.mark.parametrize("with_ui", (False, True))
@pytest.mark.parametrize(
    "message",
    [
        "不要看之前选的商品，查看第二款详情",
        "之前选的商品已经看过了，查看第二款详情",
    ],
)
@pytest.mark.asyncio
async def test_explicit_ordinal_is_not_overridden_by_previous_selection_background(
    message: str,
    with_ui: bool,
) -> None:
    result, tool = await run_detail(
        message,
        references=SessionReferences(
            candidate_product_ids=IDS[:3],
            selected_product_id=IDS[0],
        ),
        output_id=IDS[1],
        ui=UiContext(
            page="agent", candidates=tuple(UiEntity(kind="product", id=id_) for id_ in IDS[:3])
        )
        if with_ui
        else None,
    )
    assert len(tool.calls) == 1 and tool.calls[0][1]["product_id"] == str(IDS[1])
    assert task(result).data.outcome == "verified"
