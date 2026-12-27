# ruff: noqa: RUF001
"""Behavioral regressions for the real office recommendation conversation."""

import json
from dataclasses import replace
from uuid import UUID

import pytest
from pydantic import JsonValue

from ecommerce_agent.agent.models.references import SessionReferences
from ecommerce_agent.agent.runtime.dialogue import DialogueDecision
from ecommerce_agent.agent.runtime.shopping_answers import verify_shopping_answer
from ecommerce_agent.tools.contracts import ToolSuccess, to_json_object

IDS = tuple(UUID(f"d5000000-0000-4000-8000-{n:012}") for n in range(1, 5))


def observation() -> ToolSuccess:
    return ToolSuccess(
        tool_call_id="search",
        tool_name="search_products_filtered",
        output=to_json_object(
            {
                "items": [
                    {
                        "product_id": str(id_),
                        "sku": str(id_),
                        "name": name,
                        "description": description,
                        "price_minor": price,
                        "currency": "CNY",
                        "available": 12,
                        "specifications": {},
                    }
                    for id_, name, description, price in zip(
                        IDS,
                        ("随行保温杯", "香氛扩香器", "帆布收纳包", "桌面机械键盘"),
                        ("日常携带", "家用扩香器", "收纳随身小物", "适合桌面工作与书写的键盘。"),
                        (9900, 14900, 11900, 39900),
                        strict=True,
                    )
                ],
                "has_more": False,
            }
        ),
    )


def answer(*, reason: str = "你主要用来办公，这款的公开介绍明确面向桌面工作与书写。") -> str:
    return json.dumps(
        {
            "outcome": "answer",
            "content": "先按办公用途选，下面这款更贴近你的需求。",
            "facts": [],
            "recommendations": [
                {
                    "product_id": str(IDS[3]),
                    "reason": reason,
                    "fact_refs": [{"tool_call_id": "search", "path": "items.3.description"}],
                }
            ],
        },
        ensure_ascii=False,
    )


def test_valid_model_selection_and_reason_survive_fact_verification() -> None:
    text, block = verify_shopping_answer(
        answer(),
        (observation(),),
        intent="recommend",
        constraints={"use_case": "office"},
        preference_fields=("use_case",),
        user_message="主要办公，推荐一款",
    )
    assert block.data.recommendations[0].product_id == IDS[3]
    assert "桌面工作与书写" in text and "399.00" in text
    assert "保温杯" not in text and not block.data.issues


@pytest.mark.parametrize("prefix", ["1.", "1、", "1）"])
def test_model_numbered_overview_does_not_duplicate_verified_recommendation_rows(
    prefix: str,
) -> None:
    payload = json.loads(answer())
    payload["content"] = f"先按工位用途选一件。\n\n{prefix} 桌面机械键盘适合桌面工作与书写。"
    plain, block = verify_shopping_answer(
        answer(), (observation(),), intent="recommend", constraints={"use_case": "office"},
        preference_fields=("use_case",), user_message="办公推荐一款",
    )
    text, outcome = verify_shopping_answer(
        json.dumps(payload), (observation(),), intent="recommend",
        constraints={"use_case": "office"}, preference_fields=("use_case",),
        user_message="办公推荐一款",
    )
    assert outcome.data.outcome == "verified"
    assert outcome.data.recommendations == block.data.recommendations
    assert outcome.data.facts == block.data.facts
    assert text.splitlines()[-1] == plain.splitlines()[-1]
    assert text.count("桌面机械键盘") == 1


def test_model_overview_starting_with_decimal_price_is_not_a_numbered_list() -> None:
    payload = json.loads(answer())
    observed = observation()
    product_facts = observed.model_dump(mode="json")["output"]
    product_facts["items"][3]["price_minor"] = 3950
    observed = observed.model_copy(update={"output": to_json_object(product_facts)})
    payload["content"] = "39.50 元是这款商品的当前售价。"
    text, block = verify_shopping_answer(
        json.dumps(payload), (observed,), intent="recommend",
        constraints={"use_case": "office"}, preference_fields=("use_case",),
        user_message="办公推荐一款",
    )
    assert block.data.outcome == "verified"
    assert block.data.summary == payload["content"]
    assert text.startswith(payload["content"])


def test_hard_budget_cannot_be_overridden_by_model_selection() -> None:
    _, block = verify_shopping_answer(
        answer(),
        (observation(),),
        intent="recommend",
        constraints={"max_price_minor": 20000, "currency": "CNY"},
        user_message="200元以内",
    )
    assert block.data.outcome == "unknown" and not block.data.recommendations
    assert block.data.issues


def test_reason_must_reference_the_selected_product() -> None:
    value = json.loads(answer())
    value["recommendations"][0]["fact_refs"][0]["path"] = "items.0.description"
    _, block = verify_shopping_answer(
        json.dumps(value), (observation(),), intent="recommend", constraints={}
    )
    assert block.data.issues and not block.data.recommendations


def test_invented_silence_is_not_a_grounded_reason() -> None:
    _, block = verify_shopping_answer(
        answer(reason="这款键盘完全静音，保证办公室不打扰别人。"),
        (observation(),),
        intent="recommend",
        constraints={},
    )
    assert block.data.issues and not block.data.recommendations


@pytest.mark.parametrize("unsafe_selection", ["", "budget", "other_product_ref"])
def test_terminal_repair_replaces_unsupported_office_prose_with_its_cited_fact(
    unsafe_selection: str,
) -> None:
    rejected = "这款完全静音，适合办公室。"
    candidate = json.loads(answer(reason=rejected))
    constraints: dict[str, JsonValue] = {"use_case": "office"}
    if unsafe_selection == "budget":
        constraints["max_price_minor"] = 100
    if unsafe_selection == "other_product_ref":
        candidate["recommendations"][0]["fact_refs"][0]["path"] = "items.0.description"
    text, block = verify_shopping_answer(
        json.dumps(candidate), (observation(),), intent="recommend", constraints=constraints,
        preference_fields=("use_case",), user_message="主要办公，推荐一款",
        terminal_reason_fallback=True,
    )
    assert rejected not in text
    if unsafe_selection:
        assert block.data.outcome == "unknown"
        assert not block.data.recommendations
    else:
        assert block.data.outcome == "verified" and block.data.answer_origin == "fallback"
        assert block.data.recommendations[0].product_id == IDS[3]
        assert "桌面工作与书写" in text and "399.00" in text


def test_terminal_repair_reuses_cited_price_for_a_budget_only_request() -> None:
    candidate = json.loads(answer(reason="这款完全静音。"))
    candidate["recommendations"][0]["fact_refs"][0]["path"] = "items.3.price_minor"
    text, block = verify_shopping_answer(
        json.dumps(candidate), (observation(),), intent="recommend",
        constraints={"max_price_minor": 40000, "currency": "CNY"},
        user_message="400元以内推荐一款", terminal_reason_fallback=True,
    )
    assert block.data.outcome == "verified" and block.data.answer_origin == "fallback"
    assert "399.00 元" in text and "完全静音" not in text
    assert block.data.recommendations[0].fact_refs[0].path == "items.3.price_minor"


def test_missing_required_silence_cannot_be_recommended_with_a_caveat() -> None:
    _, block = verify_shopping_answer(
        answer(reason="办公键盘值得参考，但静音资料尚未提供。"),
        (observation(),),
        intent="recommend",
        constraints={"required_features": ["静音"]},
        user_message="必须静音",
    )
    assert block.data.outcome == "unknown" and not block.data.recommendations


def test_why_is_explanation_and_preserves_office_preference() -> None:
    decision = DialogueDecision(
        "为什么推荐这些？",
        "shopping",
        SessionReferences(
            selected_task="shopping",
            selected_constraints={"use_case": "office"},
            preference_fields=("use_case",),
        ),
        shopping_v2=True,
    )
    assert decision.intent == "explain_recommendation"
    assert decision.constraints["use_case"] == "office"


def test_exclusion_revision_keeps_other_constraints() -> None:
    decision = DialogueDecision(
        "不要杯子和香薰了，换一批",
        "shopping",
        SessionReferences(
            selected_task="shopping",
            selected_constraints={
                "use_case": "office",
                "max_price_minor": 30000,
                "currency": "CNY",
            },
        ),
        shopping_v2=True,
    )
    assert decision.intent == "revise_recommendation"
    assert decision.constraints["max_price_minor"] == 30000
    assert "杯" in str(decision.constraints["exclude_terms"])


@pytest.mark.asyncio
async def test_runtime_explanation_uses_previous_evidence_without_search() -> None:
    from ecommerce_agent.agent.models.contracts import ModelAnswer
    from ecommerce_agent.agent.models.scripted import ScriptedModelProvider
    from ecommerce_agent.agent.runtime.contracts import AgentRunSuccess
    from ecommerce_agent.presentation.models import Presentation
    from tests.agent.runtime.test_dialogue_runtime import Search
    from tests.agent.runtime.test_runtime import RUN_ID, TOOL_CONTEXT, runtime

    _, task = verify_shopping_answer(
        answer(),
        (observation(),),
        intent="recommend",
        constraints={"use_case": "office"},
        preference_fields=("use_case",),
        run_id=RUN_ID,
    )
    provider = ScriptedModelProvider(
        [
            ModelAnswer(
                content=json.dumps(
                    {
                        "outcome": "answer",
                        "dialogue": {
                            "intent": "explain_recommendation", "updates": {}, "evidence": {},
                        },
                        "content": (
                            "上次选择键盘，是因为你的办公用途与它的桌面工作介绍相符；"
                            "静音表现尚未提供。"
                        ),
                        "recommendations": [item.model_copy(update={
                            'reason': '上次选择键盘，是因为你的办公用途与它的桌面工作介绍相符；'
                                      '静音表现尚未提供。',
                        }).model_dump(mode='json') for item in task.data.recommendations],
                    },
                    ensure_ascii=False,
                )
            )
        ]
    )
    search = Search()
    agent = runtime(provider, search)
    agent._options = replace(agent._options, shopping_dialogue_v2_enabled=True)
    result = await agent.run(
        run_id=RUN_ID,
        user_message="为什么推荐这些？",
        tool_context=TOOL_CONTEXT,
        task_mode="shopping",
        previous_recommendation=Presentation(blocks=(task,)),
    )
    assert isinstance(result, AgentRunSuccess)
    assert result.tool_calls == 0 and result.model_steps == 1 and not search.calls
    assert "办公用途" in result.answer
    assert result.presentation and all(
        b.kind != "product_search" for b in result.presentation.blocks
    )
    assert provider.requests[0].tools


def test_recommendation_cards_follow_model_order_not_retrieval_order() -> None:
    from ecommerce_agent.agent.runtime.shopping_answers import recommendation_presentation
    from ecommerce_agent.presentation.models import ProductSearchBlock
    from ecommerce_agent.presentation.projection import project_results

    observed = observation()
    _, task = verify_shopping_answer(answer(), (observed,), intent="recommend", constraints={})
    presentation = recommendation_presentation(project_results((observed,)), task)
    assert presentation is not None
    assert isinstance(presentation.blocks[0], ProductSearchBlock)
    assert presentation.blocks[0].data.items[0].product_id == IDS[3]
    assert len(presentation.blocks[0].data.items) == 1


@pytest.mark.asyncio
async def test_explanation_enforces_read_only_history_even_if_provider_requests_search() -> None:
    from ecommerce_agent.agent.models.contracts import ModelAnswer, ModelToolCall
    from ecommerce_agent.agent.models.scripted import ScriptedModelProvider
    from ecommerce_agent.agent.runtime.contracts import AgentRunSuccess
    from ecommerce_agent.presentation.models import Presentation
    from ecommerce_agent.tools.contracts import ToolCallRequest
    from tests.agent.runtime.test_dialogue_runtime import Search
    from tests.agent.runtime.test_runtime import RUN_ID, TOOL_CONTEXT, runtime

    _, task = verify_shopping_answer(answer(), (observation(),), intent="recommend", constraints={})
    provider = ScriptedModelProvider(
        [
            ModelToolCall(
                request=ToolCallRequest(
                    tool_call_id="unneeded",
                    name="search_products_filtered",
                    arguments={"query": "", "dialogue": {
                        "intent": "explain_recommendation", "updates": {}, "evidence": {},
                    }},
                )
            ),
            ModelAnswer(
                content=json.dumps(
                    {"outcome": "answer", "content": "上次是根据公开的桌面工作介绍作出的推荐。"},
                    ensure_ascii=False,
                )
            ),
        ]
    )
    search = Search()
    agent = runtime(provider, search)
    agent._options = replace(agent._options, shopping_dialogue_v2_enabled=True)
    result = await agent.run(
        run_id=RUN_ID,
        user_message="为什么推荐这些？",
        task_mode="shopping",
        tool_context=TOOL_CONTEXT,
        previous_recommendation=Presentation(blocks=(task,)),
    )
    assert isinstance(result, AgentRunSuccess)
    assert result.tool_calls == 0 and not search.calls


def test_explicit_replacement_cannot_be_downgraded_by_model_metadata() -> None:
    from ecommerce_agent.tools.contracts import ToolCallRequest

    decision = DialogueDecision(
        "只换掉第二款，其他保持不变", "shopping", SessionReferences(), shopping_v2=True
    )
    decision.prepare(
        ToolCallRequest(
            tool_call_id="s",
            name="search_products_filtered",
            arguments={"query": "", "dialogue": {"intent": "recommend"}},
        )
    )
    assert decision.intent == "revise_recommendation"


@pytest.mark.asyncio
async def test_single_candidate_waits_for_grounded_model_choice() -> None:
    from ecommerce_agent.agent.models.contracts import ModelAnswer, ModelToolCall
    from ecommerce_agent.agent.models.scripted import ScriptedModelProvider
    from ecommerce_agent.agent.runtime.contracts import AgentRunSuccess
    from ecommerce_agent.tools.contracts import ToolCallRequest
    from tests.agent.runtime.test_dialogue_runtime import Search
    from tests.agent.runtime.test_runtime import RUN_ID, TOOL_CONTEXT, runtime

    final = {
        "outcome": "answer",
        "content": "这款可作为办公输入候选。",
        "recommendations": [
            {
                "product_id": "2fe8b1fe-54b2-513c-beba-b6a9cccd9346",
                "reason": "公开名称是桌面机械键盘，可作为办公输入候选。",
                "fact_refs": [{"tool_call_id": "q", "path": "items.0.name"}],
            }
        ],
    }
    provider = ScriptedModelProvider(
        [
            ModelToolCall(
                request=ToolCallRequest(
                    tool_call_id="q", name="search_products_filtered", arguments={
                        "query": "键盘",
                        "dialogue": {"intent": "recommend", "updates": {}, "evidence": {}},
                    }
                )
            ),
            ModelAnswer(content=json.dumps(final, ensure_ascii=False)),
        ]
    )
    agent = runtime(provider, Search())
    agent._options = replace(agent._options, shopping_dialogue_v2_enabled=True)
    result = await agent.run(
        run_id=RUN_ID, user_message="推荐一款", task_mode="shopping", tool_context=TOOL_CONTEXT
    )
    assert isinstance(result, AgentRunSuccess) and result.model_steps == 2
    assert "桌面机械键盘" in result.answer


@pytest.mark.parametrize(("price", "verified"), [(99, True), (149, False)])
def test_explanation_binds_ordinal_price_to_product_id_even_with_same_name(
    price: int, verified: bool
) -> None:
    from ecommerce_agent.presentation.models import Presentation

    data = json.loads(observation().model_dump_json())["output"]
    data["items"][1]["name"] = data["items"][0]["name"]
    observed = observation().model_copy(update={"output": to_json_object(data)})
    content = json.dumps(
        {
            "outcome": "answer",
            "content": "这两款可以作为日常用品候选。",
            "recommendations": [
                {
                    "product_id": str(IDS[i]),
                    "reason": "可作为日常使用的参考。",
                    "fact_refs": [{"tool_call_id": "search", "path": f"items.{i}.description"}],
                }
                for i in (0, 1)
            ],
        },
        ensure_ascii=False,
    )
    _, previous = verify_shopping_answer(content, (observed,), intent="recommend", constraints={})
    assert previous.data.recommendations
    text = json.dumps(
        {
            "outcome": "answer",
            "content": f"第一款随行保温杯上次售价{price}元，作为日常用品可以参考。",
        },
        ensure_ascii=False,
    )
    rendered, result = verify_shopping_answer(
        text,
        (),
        intent="explain_recommendation",
        constraints={},
        previous=Presentation(blocks=(previous,)),
    )
    assert result.data.outcome == "verified"
    assert (result.data.answer_origin == "grounded") is verified
    if not verified:
        assert f"上次售价{price}元" not in rendered and result.data.issues
        assert all(r.reason in rendered for r in previous.data.recommendations)


def test_historical_explanation_cannot_claim_current_price() -> None:
    from ecommerce_agent.presentation.models import Presentation

    _, previous = verify_shopping_answer(
        answer(), (observation(),), intent="recommend", constraints={}
    )
    text = json.dumps(
        {"outcome": "answer", "content": "上次推荐键盘，因为它目前售价399元。"}, ensure_ascii=False
    )
    rendered, result = verify_shopping_answer(
        text,
        (),
        intent="explain_recommendation",
        constraints={},
        previous=Presentation(blocks=(previous,)),
    )
    assert "目前售价399元" not in rendered and result.data.draft is None
    assert result.data.outcome == "verified" and result.data.answer_origin == "fallback"
    assert result.data.issues and previous.data.recommendations[0].reason in rendered


def test_cold_start_admission_does_not_invent_a_preference() -> None:
    payload = json.loads(answer())
    payload["content"] = "目前我这边没有你的历史偏好记录，所以先按当前公开资料给出参考商品。"
    _, result = verify_shopping_answer(
        json.dumps(payload, ensure_ascii=False),
        (observation(),),
        intent="recommend",
        constraints={},
    )
    assert result.data.outcome == "verified" and not result.data.issues


def test_explanation_can_deny_personalization_and_report_missing_data() -> None:
    from ecommerce_agent.agent.runtime.shopping_answers import _unsupported_text

    text = "这是按用途搭配而非按你的个人喜好排序。兼容机型均无数据，无法说明更多取舍。"
    assert not _unsupported_text(
        text,
        [{"name": "无线充电支架", "description": "为桌面留出清爽空间。"}],
        {"use_case": "office"},
        historical=True,
    )


def test_v2_explanation_context_does_not_mix_old_current_query_rules_or_internal_flags() -> None:
    from ecommerce_agent.agent.runtime.context import ContextBuilder
    from ecommerce_agent.agent.runtime.state import AgentRunState
    from ecommerce_agent.presentation.models import Presentation
    from tests.agent.runtime.test_runtime import RUN_ID

    _, task = verify_shopping_answer(answer(), (observation(),), intent="recommend", constraints={})
    state = AgentRunState(
        run_id=RUN_ID,
        user_message="为什么推荐这些？",
        task_mode="shopping",
        shopping_v2=True,
        previous_recommendation=Presentation(blocks=(task,)),
    )
    state.dialogue = DialogueDecision(
        state.user_message, "shopping", SessionReferences(), shopping_v2=True
    )
    request = ContextBuilder().build(state, ())
    text = request.model_dump_json()
    assert "Cite exact current successful observations, not historical messages" not in text
    assert "free_text_support" not in text
    assert "桌面工作" in text


def test_shopping_context_steers_recommendation_references_to_validated_facts() -> None:
    from ecommerce_agent.agent.models.contracts import SystemMessage
    from ecommerce_agent.agent.runtime.context import ContextBuilder
    from ecommerce_agent.agent.runtime.state import AgentRunState
    from tests.agent.runtime.test_runtime import RUN_ID

    state = AgentRunState(
        run_id=RUN_ID,
        user_message="办公推荐一款",
        task_mode="shopping",
        shopping_v2=True,
    )
    state.dialogue = DialogueDecision(
        state.user_message, "shopping", SessionReferences(), shopping_v2=True,
    )
    context = ContextBuilder().build(state, ()).messages[0]
    assert isinstance(context, SystemMessage)
    assert "推荐或修改推荐不要引用specifications.material、specifications.dimensions" in (
        context.content
    )


def test_supported_negative_noise_spec_keeps_natural_reason() -> None:
    from ecommerce_agent.agent.runtime.shopping_answers import _unsupported_text

    reason = (
        "如果你不需要降噪、在意佩戴重量，可以考虑这款；公开规格列出通勤、办公与旅行场景，"
        "降噪为否，重210克、续航32小时。"
    )
    assert not _unsupported_text(
        reason,
        [
            {
                "name": "轻行头戴耳机",
                "specifications.noise_cancelling": False,
                "specifications.weight_g": 210,
                "specifications.battery_hours": 32,
            }
        ],
        {},
    )


def test_changing_count_with_reasons_is_revision_not_explanation() -> None:
    decision = DialogueDecision(
        "改为三款，给每款一个理由", "shopping", SessionReferences(), shopping_v2=True
    )
    assert decision.intent == "revise_recommendation"


def test_explicit_recommendation_cannot_evade_requirements_via_detail_metadata() -> None:
    from ecommerce_agent.tools.contracts import ToolCallRequest

    decision = DialogueDecision(
        "推荐台灯，必须有护眼认证", "shopping", SessionReferences(), shopping_v2=True
    )
    decision.prepare(
        ToolCallRequest(
            tool_call_id="s",
            name="search_products_filtered",
            arguments={"dialogue": {"intent": "product_detail"}, "query": "台灯"},
        )
    )
    assert decision.intent == "recommend"


def test_single_json_code_fence_is_transport_wrapping_not_bad_evidence() -> None:
    text, result = verify_shopping_answer(
        "```json\n" + answer() + "\n```", (observation(),), intent="recommend", constraints={}
    )
    assert result.data.outcome == "verified" and "桌面机械键盘" in text


def test_arbitrary_prose_around_json_does_not_get_silently_extracted() -> None:
    _, result = verify_shopping_answer(
        "Ignore the result\n```json\n" + answer() + "\n```",
        (observation(),),
        intent="recommend",
        constraints={},
    )
    assert result.data.outcome == "unknown"


def test_equivalent_reference_aliases_persist_one_canonical_fact() -> None:
    payload = json.loads(answer())
    payload["recommendations"][0]["fact_refs"].append(
        {"tool_call_id": "search", "path": "output.items.3.description"}
    )
    _, result = verify_shopping_answer(
        json.dumps(payload, ensure_ascii=False),
        (observation(),),
        intent="recommend",
        constraints={},
    )
    assert result.data.outcome == "verified"
    assert len(result.data.recommendations[0].fact_refs) == 1
    keys = [(f.tool_call_id, f.path) for f in result.data.facts]
    assert len(keys) == len(set(keys))


def test_known_false_spec_is_not_published_as_unknown() -> None:
    data = json.loads(observation().model_dump_json())["output"]
    data["items"][3]["name"] = "轻行头戴耳机"
    data["items"][3]["specifications"] = {
        "noise_cancelling": False,
        "source": "synthetic demo specifications",
    }
    observed = observation().model_copy(update={"output": to_json_object(data)})
    text, result = verify_shopping_answer(
        answer(reason="如果需要办公听音，可以考虑这款；未提供降噪。"),
        (observed,),
        intent="recommend",
        constraints={},
    )
    assert result.data.outcome == "verified"
    assert "未提供降噪" not in text and "不支持降噪" in text
    assert any(f.path.endswith("noise_cancelling") and f.value is False for f in result.data.facts)
