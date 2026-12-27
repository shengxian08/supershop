from ecommerce_agent.portfolio.catalog_seed import PRODUCTS


def test_catalog_adds_distinct_headphone_candidates_with_sourced_synthetic_specs() -> None:
    assert len(PRODUCTS) == 15
    assert len({p.product_id for p in PRODUCTS}) == 15
    candidates = [p for p in PRODUCTS[1:] if p.specifications.product_type == "headphones"]
    assert len(candidates) == 3
    assert {p.specifications.wearing_style for p in candidates} == {"over_ear", "in_ear"}
    assert all(p.specifications.source == "synthetic demo specifications" for p in candidates)
    assert all(p.specifications.weight_g is not None for p in candidates)
    assert all(p.specifications.battery_hours is not None for p in candidates)
    assert all("合成" in p.name and "合成" in p.description for p in candidates)
    assert all(p.has_image for p in candidates)


def test_original_headphone_publishes_user_authorized_synthetic_specs() -> None:
    assert hasattr(PRODUCTS[0], "specifications")
    specs = PRODUCTS[0].specifications
    assert specs.product_type == "headphones"
    assert specs.wearing_style == "over_ear"
    assert specs.weight_g == 260 and specs.battery_hours == 40
    assert specs.noise_cancelling is True
    assert specs.use_cases == ("commute", "office", "travel")
    assert specs.source == "synthetic demo specifications"


def test_every_demo_product_has_sourced_category_appropriate_specifications() -> None:
    for product in PRODUCTS:
        specs = product.specifications
        assert specs.product_type is not None
        assert specs.weight_g is not None and specs.material and specs.dimensions
        assert specs.use_cases and specs.source == "synthetic demo specifications"
        if specs.product_type == "headphones":
            assert specs.wearing_style and specs.battery_hours is not None
            assert specs.noise_cancelling is not None
        else:
            assert specs.wearing_style is None and specs.noise_cancelling is None
    assert PRODUCTS[12].specifications.weight_g == 210
    assert PRODUCTS[12].specifications.noise_cancelling is False
    assert PRODUCTS[13].specifications.battery_hours == 48
    assert PRODUCTS[14].specifications.use_cases == ("commute", "sport", "travel")


def test_published_product_storage_defaults_specifications_to_an_empty_object() -> None:
    from ecommerce_agent.infrastructure.database.models import ProductRow

    assert "specifications" in ProductRow.__table__.columns
    column = ProductRow.__table__.columns["specifications"]
    assert not column.nullable
    assert column.server_default is not None
    assert str(column.server_default.arg) == "'{}'::jsonb"
