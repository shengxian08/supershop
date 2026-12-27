# ruff: noqa: RUF001
import pytest

from tests.agent.runtime.test_shopping_reason_claims_v14 import _verify


@pytest.mark.parametrize("noise", [False, True, None])
@pytest.mark.parametrize("reason", [
    "不带降噪。", "公开规格标注不带主动降噪。", "不具备降噪。", "不具备主动降噪功能。",
    "降噪规格为不支持。", "降噪规格标注为不支持。",
])
def test_negative_noise_attribute_matches_only_published_false(
    noise: bool | None, reason: str,
) -> None:
    _, data = _verify(reason, name="轻行耳机", description="公开演示规格。",
                      specifications={"source": "published", "noise_cancelling": noise})
    assert (data.outcome == "verified") is (noise is False)


@pytest.mark.parametrize("reason", ["不带降噪也支持降噪。", "不是不带降噪。"])
def test_negation_cannot_authorize_another_positive_or_double_negative_claim(reason: str) -> None:
    _, data = _verify(reason, name="轻行耳机", description="公开演示规格。",
                      specifications={"source": "published", "noise_cancelling": False})
    assert data.outcome == "unknown" and not data.recommendations


def test_published_weight_corrects_mixed_absence_without_certifying_wearing_experience() -> None:
    reason = "公开规格支持降噪、续航48小时；重量等佩戴感受资料未提供。"
    text, data = _verify(reason, name="旅途耳机", description="公开演示规格。",
                        specifications={"source": "published", "noise_cancelling": True,
                                        "battery_hours": 48, "weight_g": 265})
    assert data.outcome == "verified"
    assert "重量265克" in text and "重量等佩戴感受资料未提供" not in text
    assert "佩戴感受资料未提供" in text
    assert any(ref.path == "items.0.specifications.weight_g"
               for ref in data.recommendations[0].fact_refs)


@pytest.mark.parametrize("reason", [
    "实测重量未提供；佩戴感受资料未提供。", "我的行李重量未提供。",
    "重量未提供实测数据。", "重量资料未提供具体测量方法。",
    "实测：重量未提供。", "我的行李：重量未提供。",
])
def test_published_weight_does_not_certify_other_subject_or_unmeasured_weight(reason: str) -> None:
    text, data = _verify(reason, specifications={"source": "published", "weight_g": 265})
    assert data.outcome == "verified" and reason in text
    assert "重量265克" not in text


def test_unsourced_weight_cannot_correct_an_unknown_claim() -> None:
    reason = "重量等佩戴感受资料未提供。"
    text, data = _verify(reason, specifications={"source": None, "weight_g": 265})
    assert data.outcome == "verified" and reason in text and "重量265克" not in text
