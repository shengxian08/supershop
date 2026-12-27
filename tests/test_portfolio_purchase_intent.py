# ruff: noqa: RUF001
import pytest


@pytest.mark.parametrize(
    ("message", "query", "quantity"),
    [
        ("我想买耳机", "耳机", 1),
        ("请购买 2 件青岚降噪耳机。", "青岚降噪耳机", 2),
        ("买pf-dig-speaker-01", "pf-dig-speaker-01", 1),
        ("请帮我买耳机五件！", "耳机", 5),
        *[(f"购买{n}件耳机", "耳机", n) for n in range(1, 6)],
        ("买两件耳机", "耳机", 2),
        ("买青岚降噪耳机（合成商品）", "青岚降噪耳机（合成商品）", 1),
        ("帮我购买这把折叠雨伞", "折叠雨伞", 1),
        ("购买 折叠雨伞 1 把", "折叠雨伞", 1),
        ("请帮我买两把折叠雨伞", "折叠雨伞", 2),
        ("买一副耳机", "耳机", 1),
        ("买这本笔记本三本", "笔记本", 3),
        ("买一双运动鞋", "运动鞋", 1),
        ("帮我购买这件商品", "这个", 1),
        ("就是这个买一件", "这个", 1),
        ("就买这个", "这个", 1),
        ("买这款", "这个", 1),
        ("就这款买一件", "这个", 1),
    ],
)
def test_parse_direct_full_sentence_purchase(message: str, query: str, quantity: int) -> None:
    from ecommerce_agent.portfolio.purchase_intent import PurchaseIntent, parse_purchase_intent

    assert parse_purchase_intent(message) == PurchaseIntent(query, quantity)


@pytest.mark.parametrize(
    "message",
    [
        "",
        "耳机",
        "查看耳机",
        "不要买耳机",
        "别买耳机",
        "我不想买耳机",
        "如果便宜就买耳机",
        "买耳机如果有货",
        "买耳机的话",
        "买耳机和音箱",
        "买耳机与音箱",
        "买耳机以及音箱",
        "买耳机再买音箱",
        "买耳机或音箱",
        "买耳机，音箱",
        "买耳机、音箱",
        "买耳机各一件",
        "买耳机不要付款",
        "买耳机但不要付款",
        "买耳机并且买音箱",
        "买耳机?",
        "买耳机？",
        "买耳机\n买音箱",
        "买耳机\t",
        "买耳机%",
        "买耳机'",
        "买耳机🙂",
        "买耳机/音箱",
        "买0件耳机",
        "买6件耳机",
        "买99件耳机",
        "买两三件耳机",
        "买2件耳机3件",
        "买耳机6件",
        "买耳机 and 音箱",
        "买耳机 or 音箱",
        "买耳机 if cheap",
        "买耳机 unless expensive",
        "买耳机有货才付款",
        "买耳机跟音箱",
        "买耳机加音箱",
        "买耳机and音箱",
        "买耳机无须付款",
        "买六把雨伞",
        "买两把雨伞三把",
        "买雨伞0把",
        "买雨伞6把",
        "就是这个不买一件",
        "这个如果便宜就买一件",
    ],
)
def test_reject_non_direct_or_unsupported_purchase(message: str) -> None:
    from ecommerce_agent.portfolio.purchase_intent import parse_purchase_intent

    assert parse_purchase_intent(message) is None


@pytest.mark.parametrize(
    "message", ["买耳机买音箱", "买耳机购买音箱", "买耳机下单音箱", "买耳机2件音箱"]
)
def test_reject_repeated_purchase_actions_and_embedded_quantities(message: str) -> None:
    from ecommerce_agent.portfolio.purchase_intent import parse_purchase_intent

    assert parse_purchase_intent(message) is None


@pytest.mark.parametrize(
    "message",
    [
        "买耳机还是音箱",
        "买耳机连同音箱",
        "买耳机顺便音箱",
        "买耳机要是便宜",
        "买耳机假设有折扣",
    ],
)
def test_reject_alternative_choice_wording(message: str) -> None:
    from ecommerce_agent.portfolio.purchase_intent import parse_purchase_intent

    assert parse_purchase_intent(message) is None


def test_reference_purchase_uses_persisted_selection_over_candidate_position() -> None:
    from uuid import uuid4

    from ecommerce_agent.agent.models.references import SessionReferences
    from ecommerce_agent.portfolio.purchase_intent import resolve_purchase_intent

    first, selected = uuid4(), uuid4()
    refs = SessionReferences(product_ids=(selected,), candidate_product_ids=(first, selected),
                             selected_product_id=selected)
    intent = resolve_purchase_intent("帮我购买这件商品", refs)
    assert intent is not None and intent.product_id == selected and intent.quantity == 1


def test_latest_product_detail_takes_precedence_over_an_older_selection() -> None:
    from uuid import uuid4

    from ecommerce_agent.agent.models.references import SessionReferences
    from ecommerce_agent.portfolio.purchase_intent import resolve_purchase_intent

    older, latest = uuid4(), uuid4()
    refs = SessionReferences(product_ids=(latest,), candidate_product_ids=(older, latest),
                             selected_product_id=older, last_turn_intent="product_detail")
    intent = resolve_purchase_intent("就是这个买一件", refs)
    assert intent is not None and intent.product_id == latest


def test_persisted_detail_focus_wins_when_previous_selection_is_still_in_memory() -> None:
    from uuid import uuid4

    from ecommerce_agent.agent.models.references import SessionReferences
    from ecommerce_agent.portfolio.purchase_intent import resolve_purchase_intent

    older, latest = uuid4(), uuid4()
    refs = SessionReferences(product_ids=(older, latest), selected_product_id=older,
                             focused_product_id=latest)
    intent = resolve_purchase_intent("买这款", refs)
    assert intent is not None and intent.product_id == latest


@pytest.mark.parametrize("truncated", [False, True])
def test_reference_purchase_cannot_guess_ambiguous_or_truncated_products(truncated: bool) -> None:
    from uuid import uuid4

    from ecommerce_agent.agent.models.references import SessionReferences
    from ecommerce_agent.portfolio.purchase_intent import resolve_purchase_intent

    ids = (uuid4(),) if truncated else (uuid4(), uuid4())
    refs = SessionReferences(product_ids=ids, products_truncated=truncated)
    assert resolve_purchase_intent("就是这个买一件", refs) is None


def test_detail_focus_cannot_bypass_truncated_context() -> None:
    from uuid import uuid4

    from ecommerce_agent.agent.models.references import SessionReferences
    from ecommerce_agent.portfolio.purchase_intent import resolve_purchase_intent

    product = uuid4()
    refs = SessionReferences(product_ids=(product,), focused_product_id=product,
                             selected_product_id=product, products_truncated=True)
    assert resolve_purchase_intent("买这个", refs) is None


def test_complete_detail_focus_is_not_blocked_by_an_older_truncated_candidate_list() -> None:
    from uuid import uuid4

    from ecommerce_agent.agent.models.references import SessionReferences
    from ecommerce_agent.portfolio.purchase_intent import resolve_purchase_intent

    product = uuid4()
    refs = SessionReferences(product_ids=(product,), focused_product_id=product,
                             candidate_product_ids=(product,), candidates_truncated=True)
    intent = resolve_purchase_intent("买这个", refs)
    assert intent is not None and intent.product_id == product


def test_quantity_confirmation_inherits_only_an_unfinished_explicit_purchase() -> None:
    from ecommerce_agent.agent.models.references import SessionReferences
    from ecommerce_agent.portfolio.purchase_intent import PurchaseIntent, resolve_purchase_intent

    refs = SessionReferences()
    assert resolve_purchase_intent(
        "是的，只要一把", refs, previous_message="帮我购买这把折叠雨伞"
    ) == PurchaseIntent("折叠雨伞", 1)
    for previous in (None, "推荐一把折叠雨伞", "不要购买折叠雨伞", "你有什么功能？"):
        assert resolve_purchase_intent("是的，只要一把", refs, previous_message=previous) is None
    assert resolve_purchase_intent(
        "是的，只要一把", refs, previous_message="帮我购买这把折叠雨伞",
        previous_purchase_completed=True,
    ) is None


def test_quantity_reply_cannot_rebind_previous_pronoun_from_later_tool_observations() -> None:
    from uuid import uuid4

    from ecommerce_agent.agent.models.references import SessionReferences
    from ecommerce_agent.portfolio.purchase_intent import resolve_purchase_intent

    intended, later = uuid4(), uuid4()
    current = SessionReferences(product_ids=(later,), focused_product_id=later)
    assert resolve_purchase_intent(
        "是的，只要一件", current, previous_message="帮我购买这件商品",
    ) is None
    intent = resolve_purchase_intent(
        "是的，只要一件", current, previous_message="帮我购买这件商品",
        previous_references=SessionReferences(product_ids=(intended,), focused_product_id=intended),
    )
    assert intent is not None and intent.product_id == intended


@pytest.mark.parametrize(
    "reply", ["好的", "是的", "不买了，只要一把", "只要一把的话多少钱", "只要六把"]
)
def test_bare_agreement_or_nonpurchase_reply_never_authorizes_payment(reply: str) -> None:
    from ecommerce_agent.agent.models.references import SessionReferences
    from ecommerce_agent.portfolio.purchase_intent import resolve_purchase_intent

    assert resolve_purchase_intent(
        reply, SessionReferences(), previous_message="帮我购买折叠雨伞"
    ) is None
