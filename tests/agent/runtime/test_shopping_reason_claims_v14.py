# ruff: noqa: RUF001
"""Source-bounded regressions from development-v13; no held-out or model access."""

import json

import pytest

from ecommerce_agent.agent.runtime.shopping_answers import verify_shopping_answer
from ecommerce_agent.presentation.task_models import TaskOutcome
from ecommerce_agent.tools.contracts import ToolSuccess, to_json_object
from tests.agent.runtime.test_shopping_dialogue_v2 import IDS


def _verify(
    reason: str, *, name: str = "桌面机械键盘", description: str = "适合桌面工作与书写的键盘。",
    specifications: dict[str, object] | None = None,
) -> tuple[str, TaskOutcome]:
    observed = ToolSuccess(
        tool_call_id="search", tool_name="search_products_filtered",
        output=to_json_object({"items": [{
            "product_id": str(IDS[0]), "sku": "reason-v14", "name": name,
            "description": description, "price_minor": 11900, "currency": "CNY",
            "available": 12, "specifications": specifications or {},
        }], "has_more": False}),
    )
    text, block = verify_shopping_answer(json.dumps({
        "outcome": "answer", "content": "以下供你参考。", "recommendations": [{
            "product_id": str(IDS[0]), "reason": reason,
            "fact_refs": [{"tool_call_id": "search", "path": "items.0.description"}],
        }],
    }, ensure_ascii=False), (observed,), intent="recommend", constraints={})
    return text, block.data


def test_development_canvas_material_unknown_is_corrected_with_source_reference() -> None:
    reason = (
        "若你需要收拢桌面上的随身小物，可以考虑这款；"
        "公开介绍写明“装下随身小物的帆布包”，容量与材质资料尚未提供。"
    )
    text, data = _verify(reason, name="帆布收纳包", description="装下随身小物的帆布包")
    assert data.outcome == "verified"
    assert "材质资料尚未提供" not in text
    assert "容量资料尚未提供" in text
    assert "公开名称提及帆布" in text
    assert "100%" not in text and "纯棉" not in text
    assert data.issues and data.free_text_support == "unverified"
    assert any(ref.path == "items.0.name" for ref in data.recommendations[0].fact_refs)


@pytest.mark.parametrize("reason", [
    "若你常在桌面打字、想要一块占地不大的输入工具，可考虑这款；"
    "公开介绍明确面向桌面工作与书写，轴体等参数尚未提供。",
    "这款机身小巧，适合桌面使用。",
    "如果你希望有紧凑的输入工具，可考虑这款。",
    "这款键盘宽30厘米。",
])
def test_unsupported_size_claim_including_conditional_advice_is_rejected(reason: str) -> None:
    _, data = _verify(reason)
    assert data.outcome == "unknown" and data.issues
    assert not data.recommendations


@pytest.mark.parametrize("reason", [
    "若你更在意轻便，这款公开规格标注约210克，是三款候选里最轻的；"
    "续航约32小时，但明确不支持降噪。",
    "重量约210克，比另一款轻一些。",
    "这款比其他候选更小。",
    "这款最省空间。",
])
def test_per_item_evidence_does_not_authorize_physical_comparative(reason: str) -> None:
    _, data = _verify(reason, name="轻行头戴耳机", description="演示耳机规格。",
                      specifications={"source": "published", "weight_g": 210,
                                      "battery_hours": 32, "noise_cancelling": False})
    assert data.outcome == "unknown" and data.issues
    assert not data.recommendations


@pytest.mark.parametrize("reason", [
    "完整材质资料尚未提供。", "具体材质比例尚未提供。", "材质成分比例未提供。",
    "公开名称提及帆布，完整的材质资料尚未提供。",
])
def test_known_material_does_not_imply_complete_composition(reason: str) -> None:
    text, data = _verify(reason, name="帆布收纳包", description="装下随身小物的帆布包")
    assert data.outcome == "verified" and not data.issues
    assert data.recommendations[0].reason == reason and reason in text


@pytest.mark.parametrize("reason", ["蓝牙版本未提供。", "具体蓝牙参数尚未提供。"])
def test_known_bluetooth_does_not_imply_version(reason: str) -> None:
    text, data = _verify(reason, name="蓝牙音箱", description="日常听音使用。")
    assert data.outcome == "verified" and not data.issues
    assert reason in text


@pytest.mark.parametrize(("reason", "name", "description"), [
    ("材质资料尚未提供具体比例。", "帆布收纳包", "装下随身小物的帆布包"),
    ("材质资料未提供完整成分。", "帆布收纳包", "装下随身小物的帆布包"),
    ("材质信息未说明详细参数。", "帆布收纳包", "装下随身小物的帆布包"),
    ("面料未提供比例。", "帆布收纳包", "装下随身小物的帆布包"),
    ("材质未提供成分比例。", "帆布收纳包", "装下随身小物的帆布包"),
    ("蓝牙信息未提供版本参数。", "蓝牙音箱", "日常听音使用。"),
    ("蓝牙资料尚未提供参数。", "蓝牙音箱", "日常听音使用。"),
    ("连接方式未提供具体型号。", "蓝牙音箱", "日常听音使用。"),
])
def test_suffix_qualified_unknown_is_preserved(
    reason: str, name: str, description: str,
) -> None:
    text, data = _verify(reason, name=name, description=description)
    assert data.outcome == "verified" and not data.issues
    assert data.recommendations[0].reason == reason and reason in text
    assert all(ref.path != "items.0.name" for ref in data.recommendations[0].fact_refs)


@pytest.mark.parametrize("reason", ["连接方式未提供。", "蓝牙支持情况尚未提供。"])
def test_known_connectivity_corrects_only_generic_absence(reason: str) -> None:
    text, data = _verify(reason, name="蓝牙音箱", description="日常听音使用。")
    assert data.outcome == "verified" and data.issues
    assert reason not in text and "公开名称提及蓝牙" in text
    assert "5." not in text
    assert any(ref.path == "items.0.name" for ref in data.recommendations[0].fact_refs)


@pytest.mark.parametrize("reason", ["材质未知。", "没有提供材质信息。", "未标注面料。"])
def test_material_correction_can_use_description_without_material_in_name(reason: str) -> None:
    text, data = _verify(reason, name="随身收纳包", description="装下随身小物的帆布包")
    assert data.outcome == "verified" and data.issues
    assert reason not in text and "公开介绍提及帆布" in text


@pytest.mark.parametrize("description", ["不是帆布。", "非帆布。", "帆布材质尚未提供。"])
def test_negated_or_unknown_material_does_not_authorize_correction(description: str) -> None:
    reason = "材质资料尚未提供。"
    text, data = _verify(reason, name="随身收纳包", description=description)
    assert data.outcome == "verified" and not data.issues
    assert reason in text


@pytest.mark.parametrize(("reason", "description"), [
    ("若你主要在桌面打字，可以考虑这款。", "适合桌面工作与书写的键盘。"),
    ("这款更贴近办公用途。", "适合桌面工作与书写的键盘。"),
    ("更重要的是符合桌面工作的用途。", "适合桌面工作与书写的键盘。"),
    ("尺寸资料尚未提供。", "适合桌面工作与书写的键盘。"),
    ("这款机身小巧。", "机身小巧，适合桌面工作。"),
    ("这款键盘宽30厘米。", "键盘宽30厘米，适合桌面工作。"),
    ("材质资料尚未提供。", "适合桌面工作与书写的键盘。"),
])
def test_supported_or_honestly_unknown_reason_is_preserved(reason: str, description: str) -> None:
    text, data = _verify(reason, description=description)
    assert data.outcome == "verified" and not data.issues
    assert data.recommendations[0].reason == reason and reason in text


def test_exact_absolute_weight_remains_supported() -> None:
    reason = "公开规格重量210克、续航约32小时，降噪一项标注为不支持。"
    text, data = _verify(reason, name="轻行头戴耳机", description="演示耳机规格。",
                        specifications={"source": "published", "weight_g": 210,
                                        "battery_hours": 32, "noise_cancelling": False})
    assert data.outcome == "verified" and not data.issues
    assert reason in text
