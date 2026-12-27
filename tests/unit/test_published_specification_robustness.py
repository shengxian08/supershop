from typing import Any

import pytest
from pydantic import ValidationError

from ecommerce_agent.commerce.shopping import ProductSpecifications, read_published_specifications


@pytest.mark.parametrize(
    "invalid",
    [
        {"weight_g": "unknown"},
        {"weight_g": "210"},
        {"weight_g": -1},
        {"weight_g": 0},
        {"weight_g": 100001},
        {"weight_g": 10**30},
        {"weight_g": 1.5},
        {"weight_g": 210.0},
        {"weight_g": True},
        {"battery_hours": "32"},
        {"battery_hours": -1},
        {"battery_hours": 1001},
        {"battery_hours": 1.5},
        {"battery_hours": False},
        {"wearing_style": "unknown"},
        {"product_type": "unpublished"},
        {"noise_cancelling": "false"},
        {"noise_cancelling": 1},
        {"use_cases": ["commute", "commute"]},
        {"use_cases": ["unpublished"]},
        {"use_cases": None},
        {"manufacturer_claim": "unsupported"},
        {"source": "x" * 201},
    ],
)
def test_invalid_sourced_claim_invalidates_entire_published_specification(
    invalid: dict[str, Any],
) -> None:
    published = {
        "source": "synthetic demo specifications",
        "product_type": "headphones",
        "wearing_style": "over_ear",
        "weight_g": 210,
        "battery_hours": 32,
        "noise_cancelling": False,
        "use_cases": ["commute"],
        **invalid,
    }
    assert read_published_specifications(published) == ProductSpecifications()


@pytest.mark.parametrize(
    "source", ["\u00a0", "demo\u200b", "demo\u202e", "demo\ue000", "demo\u0378"]
)
def test_unicode_blank_control_private_or_unassigned_source_is_unknown(source: str) -> None:
    assert (
        read_published_specifications({"source": source, "weight_g": 210})
        == ProductSpecifications()
    )


def test_valid_unicode_trim_and_boundary_values_are_preserved() -> None:
    result = read_published_specifications(
        {
            "source": " \u00a0demo\u00a0 ",
            "weight_g": 100000,
            "battery_hours": 0,
            "noise_cancelling": False,
            "use_cases": ["commute", "office"],
        }
    )
    assert result.source == "demo"
    assert result.weight_g == 100000
    assert result.battery_hours == 0
    assert result.noise_cancelling is False
    assert result.use_cases == ("commute", "office")


def test_material_and_dimensions_are_sourced_clean_optional_published_facts() -> None:
    legacy = ProductSpecifications(weight_g=210, source="existing published source")
    assert legacy.material is None and legacy.dimensions is None
    result = ProductSpecifications(
        material="  陶瓷  ", dimensions="  直径 10 cm x 高 22 cm  ",
        source="synthetic demo specifications",
    )
    assert result.material == "陶瓷"
    assert result.dimensions == "直径 10 cm x 高 22 cm"
    assert read_published_specifications(result.model_dump(mode="json")) == result


@pytest.mark.parametrize("field", ["material", "dimensions"])
@pytest.mark.parametrize("invalid", ["", "  ", "x" * 201, "a\u200bb", 123, False])
def test_material_and_dimensions_reject_invalid_values(field: str, invalid: object) -> None:
    with pytest.raises(ValidationError):
        ProductSpecifications.model_validate({field: invalid, "source": "synthetic demo"})


@pytest.mark.parametrize("field", ["material", "dimensions"])
def test_material_and_dimensions_alone_require_source(field: str) -> None:
    with pytest.raises(ValidationError, match="Published specifications require their source"):
        ProductSpecifications.model_validate({field: "公开参数"})
    assert ProductSpecifications.model_validate({field: "x" * 200, "source": "demo"})
