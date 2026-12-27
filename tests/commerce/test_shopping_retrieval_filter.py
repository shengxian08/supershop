import pytest
from pydantic import ValidationError

from ecommerce_agent.commerce.shopping import ProductFilter, read_published_specifications
from ecommerce_agent.infrastructure.database.agent_shopping import _relevance_score
from ecommerce_agent.infrastructure.database.models import ProductRow


def test_filter_exposes_bounded_discovery_terms_and_soft_use_case() -> None:
    assert "query_terms" in ProductFilter.model_fields
    assert "preferred_use_case" in ProductFilter.model_fields
    criteria = ProductFilter(query_terms=(" 键盘 ", "桌灯", "充电", "耳机"),
                             preferred_use_case="office")
    assert criteria.query_terms == ("键盘", "桌灯", "充电", "耳机")
    assert criteria.preferred_use_case == "office"
    assert criteria.use_case is None
    assert ProductFilter().query_terms == ()
    assert ProductFilter().preferred_use_case is None
    schema = ProductFilter.model_json_schema()["properties"]
    assert schema["query_terms"]["maxItems"] == 4


@pytest.mark.parametrize("terms", [
    ("a", "b", "c", "d", "e"), (" ",), ("x" * 101,), (123,),
])
def test_discovery_terms_reject_unbounded_or_blank_text(terms: tuple[object, ...]) -> None:
    with pytest.raises(ValidationError):
        ProductFilter.model_validate({"query_terms": terms})


def test_discovery_terms_normalize_duplicates_in_stable_order() -> None:
    assert "query_terms" in ProductFilter.model_fields
    criteria = ProductFilter(query_terms=("键盘", " 桌灯 ", "键盘"))
    assert criteria.query_terms == ("键盘", "桌灯")


@pytest.mark.parametrize(("use_case", "title"), [
    ("commute", "通勤耳机"), ("office", "无线键盘"), ("sport", "运动耳机"),
    ("travel", "便携旅行包"), ("home", "卧室香薰"), ("gaming", "电竞键盘"),
])
def test_every_supported_scene_ranks_published_text_above_unrelated_sku(
    use_case: str, title: str,
) -> None:
    criteria = ProductFilter.model_validate({"preferred_use_case": use_case})
    relevant = ProductRow(name=title, description="公开说明", category="other", sku="Z")
    unrelated = ProductRow(name="普通样品", description="公开说明", category="other",
                           sku=f"A-{use_case}-{title}")
    unknown = read_published_specifications({})
    assert _relevance_score(relevant, unknown, criteria) > _relevance_score(
        unrelated, unknown, criteria,
    )
    sourced = read_published_specifications({
        "use_cases": [use_case], "source": "published catalog fixture",
    })
    unsourced = read_published_specifications({"use_cases": [use_case]})
    assert _relevance_score(unrelated, sourced, criteria) > _relevance_score(
        relevant, unknown, criteria,
    )
    assert _relevance_score(unrelated, unsourced, criteria) == 0
