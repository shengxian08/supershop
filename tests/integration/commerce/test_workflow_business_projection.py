from collections.abc import Mapping
from dataclasses import replace
from uuid import UUID, uuid4

import pytest
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ecommerce_agent.agent.models.interaction import (
    UiEntity,
    WorkflowPlan,
    WorkflowProposal,
    WorkflowStep,
)
from ecommerce_agent.agent.models.tasks import TaskMode
from ecommerce_agent.commerce.application import CatalogManagementService
from ecommerce_agent.commerce.proposals import CatalogProposalInput, ProposalContent
from ecommerce_agent.infrastructure.database.models import AgentRunRow, CatalogMembershipRow
from ecommerce_agent.infrastructure.database.session_store import PostgresSessionStore
from ecommerce_agent.security.actor import ActorContext
from ecommerce_agent.sessions.limits import ResourceLimits
from ecommerce_agent.sessions.models import (
    BeginRunCommand,
    FinishRunCommand,
    RunStatus,
    SessionOwner,
)
from tests.integration.modules.catalog.test_catalog_management import (
    EDITOR,
    FOREIGN,
    MANAGER,
    factory,
    service,
)

__all__ = ["factory", "service"]
pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def saved_plan(
    factory: async_sessionmaker[AsyncSession],
    *,
    actor: ActorContext = MANAGER,
    mode: TaskMode = "shopping",
    root: UUID | None = None,
    steps: tuple[WorkflowStep, ...] | None = None,
    title: str = "比较商品",
) -> WorkflowPlan:
    assert actor.subject is not None
    owner = SessionOwner(actor.tenant_id, actor.customer_id, actor.subject)
    run_id = uuid4()
    store = PostgresSessionStore(
        factory,
        run_timeout_seconds=30,
        limits=ResourceLimits(owner_requests_per_minute=60, reservation_tokens=1),
    )
    await store.begin_run(
        BeginRunCommand(
            owner,
            run_id,
            uuid4(),
            uuid4(),
            None,
            "a" * 64,
            task_mode=mode,
        )
    )
    await store.finish_run(
        owner,
        FinishRunCommand(
            run_id,
            RunStatus.SUCCEEDED,
            1,
            0,
            user_text="原始输入",
            assistant_text="不应公开的运行文本",
        ),
    )
    plan = WorkflowPlan(
        id=root or run_id,
        title=title,
        task_mode=mode,
        steps=steps
        or (WorkflowStep(id="compare", kind="compare", title="比较", status="needs_input"),),
    )
    async with factory.begin() as session:
        await session.execute(
            update(AgentRunRow)
            .where(
                AgentRunRow.tenant_id == actor.tenant_id,
                AgentRunRow.id == run_id,
            )
            .values(
                workflow_plan=plan.model_dump(mode="json"),
                ui_context=(
                    {"version": 1, "page": "agent", "workflow_id": str(root)} if root else None
                ),
            )
        )
    return plan


async def test_workflows_isolate_every_owner_dimension_and_never_expose_run_text(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    from ecommerce_agent.commerce.agent_workflows import WorkflowError
    from ecommerce_agent.infrastructure.database.agent_workflows import PostgresWorkflowRepository

    plan = await saved_plan(factory)
    repo = PostgresWorkflowRepository(factory)
    for actor in (FOREIGN, EDITOR, replace(MANAGER, subject="different")):
        with pytest.raises(WorkflowError) as error:
            await repo.get(actor, plan.id)
        assert error.value.code == "WORKFLOW_NOT_FOUND"
        assert not (await repo.list(actor)).items
    result = await repo.get(MANAGER, plan.id)
    assert "不应公开" not in result.model_dump_json()
    assert "原始输入" not in result.model_dump_json()


async def test_latest_continuation_plan_is_returned_as_one_root_task(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    from ecommerce_agent.infrastructure.database.agent_workflows import PostgresWorkflowRepository

    root = await saved_plan(factory)
    await saved_plan(
        factory,
        root=root.id,
        title="继续比较",
        steps=(WorkflowStep(id="compare", kind="compare", title="比较", status="completed"),),
    )
    repo = PostgresWorkflowRepository(factory)
    result = await repo.get(MANAGER, root.id)
    assert result.title == "继续比较"
    assert result.status == "completed"
    assert [item.id for item in (await repo.list(MANAGER)).items] == [root.id]


async def test_revoked_membership_hides_merchant_tasks_but_keeps_customer_tasks(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    from ecommerce_agent.commerce.agent_workflows import WorkflowError
    from ecommerce_agent.infrastructure.database.agent_workflows import PostgresWorkflowRepository

    merchant = await saved_plan(
        factory,
        mode="merchant_ops",
        title="商家退款隐私",
        steps=(WorkflowStep(id="refund", kind="refund_recovery", title="退款"),),
    )
    customer = await saved_plan(factory)
    async with factory.begin() as session:
        await session.execute(
            update(CatalogMembershipRow)
            .where(
                CatalogMembershipRow.tenant_id == MANAGER.tenant_id,
                CatalogMembershipRow.customer_id == MANAGER.customer_id,
            )
            .values(is_active=False)
        )
    repo = PostgresWorkflowRepository(factory)
    with pytest.raises(WorkflowError) as error:
        await repo.get(MANAGER, merchant.id)
    assert error.value.code == "WORKFLOW_ACCESS_DENIED"
    page = await repo.list(MANAGER)
    assert [item.id for item in page.items] == [customer.id]
    assert "商家退款隐私" not in page.model_dump_json()


async def test_pagination_is_bounded_and_has_no_duplicate_roots(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    from ecommerce_agent.infrastructure.database.agent_workflows import PostgresWorkflowRepository

    expected = {(await saved_plan(factory)).id for _ in range(23)}
    repo = PostgresWorkflowRepository(factory)
    first = await repo.list(MANAGER)
    assert len(first.items) == 20 and first.has_more and first.next_cursor is not None
    second = await repo.list(MANAGER, UUID(first.next_cursor))
    assert len(second.items) == 3 and not second.has_more and second.next_cursor is None
    assert {item.id for item in (*first.items, *second.items)} == expected


async def test_proposal_must_belong_to_the_root_or_an_owned_continuation(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    from ecommerce_agent.infrastructure.database.agent_workflows import PostgresWorkflowRepository
    from ecommerce_agent.infrastructure.database.catalog_proposals import (
        PostgresCatalogProposalRepository,
    )
    from ecommerce_agent.modules.catalog.management import CatalogScope

    root = await saved_plan(
        factory,
        mode="merchant_ops",
        steps=(
            WorkflowStep(id="draft", kind="catalog_change", title="保存草稿", operation="create"),
        ),
    )
    unrelated = await saved_plan(factory, mode="merchant_ops")
    proposals = PostgresCatalogProposalRepository(factory)
    proposed = await proposals.propose(
        CatalogScope(MANAGER.tenant_id, MANAGER.customer_id, MANAGER.subject or ""),
        uuid4(),
        uuid4(),
        CatalogProposalInput(
            operation="create",
            sku="WORKFLOW-SKU",
            content=ProposalContent(
                name="真实商品", description="说明", price_minor=100, currency="CNY", images=()
            ),
        ),
        source_run_id=unrelated.id,
    )
    forged = root.model_copy(
        update={
            "steps": (
                root.steps[0].model_copy(
                    update={
                        "proposal": WorkflowProposal(
                            kind="catalog", proposal_id=proposed.proposal_id
                        )
                    }
                ),
            )
        }
    )
    async with factory.begin() as session:
        await session.execute(
            update(AgentRunRow)
            .where(AgentRunRow.id == root.id)
            .values(
                workflow_plan=forged.model_dump(mode="json"),
            )
        )
    repo = PostgresWorkflowRepository(factory)
    denied = await repo.get(MANAGER, root.id)
    assert denied.steps[0].proposal is None
    assert denied.steps[0].status == "needs_input"
    async with factory.begin() as session:
        from ecommerce_agent.infrastructure.database.models import CatalogProposalRow

        await session.execute(
            update(CatalogProposalRow)
            .where(
                CatalogProposalRow.id == proposed.proposal_id,
            )
            .values(source_run_id=root.id)
        )
    allowed = await repo.get(MANAGER, root.id)
    assert allowed.steps[0].proposal is not None
    assert allowed.steps[0].proposal.proposal_id == proposed.proposal_id
    assert allowed.steps[0].status == "needs_confirmation"


async def test_refund_projection_uses_real_refund_state_and_case_recovery(
    factory: async_sessionmaker[AsyncSession],
    service: CatalogManagementService,
) -> None:
    from ecommerce_agent.infrastructure.database.agent_workflows import PostgresWorkflowRepository
    from tests.integration.commerce.test_refund_reviews import setup_review

    _, _, work, _, _ = await setup_review(factory, service)
    root = await saved_plan(
        factory,
        mode="merchant_ops",
        steps=(
            WorkflowStep(
                id="refund",
                kind="refund_recovery",
                title="恢复退款",
                status="completed",
                target=UiEntity(kind="refund", id=work.command.refund_id),
            ),
        ),
    )
    result = await PostgresWorkflowRepository(factory).get(MANAGER, root.id)
    assert result.status == "needs_confirmation"
    assert result.steps[0].action is not None
    assert result.steps[0].action.entity_id == work.case_id
    assert "transaction_id" not in result.model_dump_json()


async def test_refund_order_number_lookup_rechecks_manager_and_tenant(
    factory: async_sessionmaker[AsyncSession],
    service: CatalogManagementService,
) -> None:
    from ecommerce_agent.commerce.purchasing import PurchaseError, scope
    from tests.integration.commerce.test_refund_reviews import setup_review

    _, _, work, repo, _ = await setup_review(factory, service)
    from tests.integration.commerce.test_payments import PROVIDER

    original = await repo.get(scope(MANAGER), work.command.refund_id, PROVIDER)
    found = await repo.get_by_order_no(scope(MANAGER), original.refund.order_no, PROVIDER)
    assert found.refund == original.refund
    for actor, code in (
        (EDITOR, "PURCHASE_FORBIDDEN"),
        (FOREIGN, "PURCHASE_NOT_FOUND"),
        (replace(MANAGER, subject="different"), "PURCHASE_FORBIDDEN"),
    ):
        with pytest.raises(PurchaseError) as error:
            await repo.get_by_order_no(scope(actor), original.refund.order_no, PROVIDER)
        assert error.value.code == code
    async with factory.begin() as session:
        await session.execute(
            update(CatalogMembershipRow)
            .where(
                CatalogMembershipRow.tenant_id == MANAGER.tenant_id,
                CatalogMembershipRow.customer_id == MANAGER.customer_id,
            )
            .values(is_active=False)
        )
    with pytest.raises(PurchaseError) as revoked:
        await repo.get_by_order_no(scope(MANAGER), original.refund.order_no, PROVIDER)
    assert revoked.value.code == "PURCHASE_FORBIDDEN"


async def test_composition_registers_read_only_refund_lookup_and_workflow_reader(
    factory: async_sessionmaker[AsyncSession],
    service: CatalogManagementService,
) -> None:
    from unittest.mock import Mock

    from ecommerce_agent.agent.models.contracts import ModelAnswer
    from ecommerce_agent.agent.models.scripted import ScriptedModelProvider
    from ecommerce_agent.agent.runtime.contracts import AgentRuntimeOptions
    from ecommerce_agent.api.dependencies import StaticActorResolver
    from ecommerce_agent.bootstrap import _compose_api_dependencies
    from ecommerce_agent.core.readiness import ReadinessProbe
    from ecommerce_agent.tools.contracts import (
        ToolCallRequest,
        ToolContext,
        ToolSuccess,
        to_json_object,
    )
    from ecommerce_agent.tools.executor import ToolExecutorOptions
    from tests.integration.commerce.test_payments import PROVIDER
    from tests.integration.commerce.test_refund_reviews import setup_review

    _, _, work, _, _ = await setup_review(factory, service)
    deps = _compose_api_dependencies(
        engine=factory.kw["bind"],
        model_provider=ScriptedModelProvider((ModelAnswer(content="查到"),)),
        actor_resolver=StaticActorResolver(MANAGER),
        readiness_probe=Mock(spec=ReadinessProbe),
        runtime_options=AgentRuntimeOptions(4, 2, 20, 5, 4096),
        tool_options=ToolExecutorOptions(5, 16384),
        enable_catalog_proposals=True,
        store=PostgresSessionStore(factory, run_timeout_seconds=30),
    )
    assert deps.workflow_service is not None and deps.managed_refund_lookup is not None
    deps.managed_refund_lookup.configure_provider(PROVIDER)
    assert deps.task_executor is not None
    result = await deps.task_executor.execute(
        ToolCallRequest(
            tool_call_id="refund-facts",
            name="get_managed_refund",
            arguments=to_json_object(
                {
                    "refund_id": str(work.command.refund_id),
                    "order_no": None,
                }
            ),
        ),
        ToolContext(MANAGER, task_mode="merchant_ops"),
    )
    assert isinstance(result, ToolSuccess), result
    assert isinstance(result.output, Mapping)
    assert result.output["state"] == "review" and result.output["recovery_available"] is True


async def test_real_image_acceptance_remains_running_until_job_finishes(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    from ecommerce_agent.infrastructure.database.agent_workflows import PostgresWorkflowRepository
    from ecommerce_agent.infrastructure.database.image_jobs import PostgresImageJobRepository
    from ecommerce_agent.infrastructure.database.image_proposals import (
        PostgresImageProposalRepository,
    )
    from ecommerce_agent.media.jobs import ImageJobInput
    from tests.integration.commerce.test_image_jobs import scope

    root = await saved_plan(
        factory,
        mode="merchant_ops",
        steps=(WorkflowStep(id="image", kind="image_task", title="生成商品图"),),
    )
    repo = PostgresImageProposalRepository(factory)
    proposal = await repo.propose(
        scope(),
        uuid4(),
        uuid4(),
        ImageJobInput(prompt="商品主图"),
        "test-image-model",
        source_run_id=root.id,
    )
    reader = PostgresWorkflowRepository(factory)
    assert (await reader.get(MANAGER, root.id)).status == "needs_confirmation"
    accepted = await repo.confirm(
        scope(), proposal.proposal_id, proposal.digest, "test-image-model"
    )
    assert accepted.job_id is not None
    assert (await reader.get(MANAGER, root.id)).status == "running"
    await PostgresImageJobRepository(factory).cancel(scope(), accepted.job_id)
    assert (await reader.get(MANAGER, root.id)).status == "cancelled"


async def test_real_catalog_draft_and_publication_are_separate_facts(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    from ecommerce_agent.infrastructure.database.agent_workflows import PostgresWorkflowRepository
    from ecommerce_agent.infrastructure.database.catalog_proposals import (
        PostgresCatalogProposalRepository,
    )
    from tests.integration.commerce.test_proposals import create_input, scope

    root = await saved_plan(
        factory,
        mode="merchant_ops",
        steps=(
            WorkflowStep(
                id="publish", kind="catalog_change", title="发布商品", operation="publish"
            ),
        ),
    )
    proposals = PostgresCatalogProposalRepository(factory)
    draft = await proposals.propose(
        scope(), uuid4(), uuid4(), create_input(), source_run_id=root.id
    )
    applied = await proposals.confirm(scope(), draft.proposal_id, draft.digest)
    assert applied.result is not None
    reader = PostgresWorkflowRepository(factory)
    draft_plan = root.model_copy(
        update={
            "steps": (
                root.steps[0].model_copy(
                    update={
                        "proposal": WorkflowProposal(kind="catalog", proposal_id=draft.proposal_id),
                    }
                ),
            )
        }
    )
    async with factory.begin() as session:
        await session.execute(
            update(AgentRunRow)
            .where(AgentRunRow.id == root.id)
            .values(
                workflow_plan=draft_plan.model_dump(mode="json"),
            )
        )
    assert (await reader.get(MANAGER, root.id)).status == "needs_input"
    assert "草稿" in ((await reader.get(MANAGER, root.id)).steps[0].detail or "")
    publish = await proposals.propose(
        scope(),
        uuid4(),
        uuid4(),
        CatalogProposalInput(
            operation="publish",
            product_id=applied.result.product_id,
            expected_version=applied.result.version,
        ),
        source_run_id=root.id,
    )
    published_plan = root.model_copy(
        update={
            "steps": (
                root.steps[0].model_copy(
                    update={
                        "proposal": WorkflowProposal(
                            kind="catalog", proposal_id=publish.proposal_id
                        ),
                    }
                ),
            )
        }
    )
    async with factory.begin() as session:
        await session.execute(
            update(AgentRunRow)
            .where(AgentRunRow.id == root.id)
            .values(
                workflow_plan=published_plan.model_dump(mode="json"),
            )
        )
    assert (await reader.get(MANAGER, root.id)).status == "needs_confirmation"
    await proposals.confirm(scope(), publish.proposal_id, publish.digest)
    assert (await reader.get(MANAGER, root.id)).status == "completed"
    assert "已发布" in ((await reader.get(MANAGER, root.id)).steps[0].detail or "")


@pytest.mark.parametrize("kind", ["cart", "dispatch"])
async def test_confirmed_cart_and_dispatch_show_real_business_completion(
    factory: async_sessionmaker[AsyncSession],
    service: CatalogManagementService,
    kind: str,
) -> None:
    from ecommerce_agent.commerce.cart_proposals import CartProposalInput
    from ecommerce_agent.commerce.dispatch_proposals import DispatchProposalInput
    from ecommerce_agent.commerce.purchasing import scope
    from ecommerce_agent.infrastructure.database.agent_workflows import PostgresWorkflowRepository
    from ecommerce_agent.infrastructure.database.cart_proposals import (
        PostgresCartProposalRepository,
    )
    from ecommerce_agent.infrastructure.database.dispatch_proposals import (
        PostgresDispatchProposalRepository,
    )
    from tests.integration.commerce.test_fulfillment import paid_order
    from tests.integration.commerce.test_purchasing import stocked

    if kind == "cart":
        _, product_id = await stocked(factory, service)
        root = await saved_plan(
            factory,
            steps=(
                WorkflowStep(
                    id="action",
                    kind="cart_change",
                    title="加入购物车",
                    target=UiEntity(kind="product", id=product_id),
                ),
            ),
        )
        carts = PostgresCartProposalRepository(factory)
        cart = await carts.propose(
            scope(MANAGER),
            uuid4(),
            uuid4(),
            CartProposalInput(product_id=product_id, quantity=1),
            source_run_id=root.id,
        )
        reader = PostgresWorkflowRepository(factory)
        assert (await reader.get(MANAGER, root.id)).status == "needs_confirmation"
        await carts.confirm(scope(MANAGER), cart.proposal_id, cart.digest)
    else:
        _, order, _ = await paid_order(factory, service)
        root = await saved_plan(
            factory,
            mode="merchant_ops",
            steps=(
                WorkflowStep(
                    id="action",
                    kind="dispatch",
                    title="发货",
                    target=UiEntity(kind="order", id=order.order_id),
                ),
            ),
        )
        dispatches = PostgresDispatchProposalRepository(factory)
        dispatch = await dispatches.propose(
            scope(MANAGER),
            uuid4(),
            uuid4(),
            DispatchProposalInput(
                order_id=order.order_id, carrier="快递", tracking_number="TRACK123"
            ),
            source_run_id=root.id,
        )
        reader = PostgresWorkflowRepository(factory)
        assert (await reader.get(MANAGER, root.id)).status == "needs_confirmation"
        await dispatches.confirm(scope(MANAGER), dispatch.proposal_id, dispatch.digest)
    result = await reader.get(MANAGER, root.id)
    assert result.status == "completed"
    assert result.steps[0].proposal is not None


async def test_customer_refund_query_survives_merchant_revocation(
    factory: async_sessionmaker[AsyncSession],
    service: CatalogManagementService,
) -> None:
    from ecommerce_agent.infrastructure.database.agent_workflows import PostgresWorkflowRepository
    from tests.integration.commerce.test_refund_reviews import setup_review

    _, _, work, _, _ = await setup_review(factory, service)
    root = await saved_plan(
        factory,
        mode="aftersales",
        steps=(
            WorkflowStep(
                id="refund",
                kind="refund_lookup",
                title="查询我的退款",
                target=UiEntity(kind="refund", id=work.command.refund_id),
            ),
        ),
    )
    async with factory.begin() as session:
        await session.execute(
            update(CatalogMembershipRow)
            .where(
                CatalogMembershipRow.tenant_id == MANAGER.tenant_id,
                CatalogMembershipRow.customer_id == MANAGER.customer_id,
            )
            .values(is_active=False)
        )
    reader = PostgresWorkflowRepository(factory)
    assert (await reader.get(MANAGER, root.id)).status == "completed"
    assert [plan.id for plan in (await reader.list(MANAGER)).items] == [root.id]


async def test_purchase_projection_requires_its_original_receipt_and_current_payment(
    factory: async_sessionmaker[AsyncSession],
    service: CatalogManagementService,
) -> None:
    from ecommerce_agent.infrastructure.database.agent_workflows import PostgresWorkflowRepository
    from ecommerce_agent.infrastructure.database.payment_models import PaymentRow
    from ecommerce_agent.infrastructure.database.purchasing_models import PurchaseReceiptRow
    from tests.integration.commerce.test_fulfillment import paid_order

    _, order, _ = await paid_order(factory, service)
    root = await saved_plan(
        factory,
        steps=(
            WorkflowStep(
                id="buy",
                kind="cart_change",
                operation="purchase",
                title="购买",
                target=UiEntity(kind="order", id=order.order_id),
            ),
        ),
    )
    reader = PostgresWorkflowRepository(factory)
    missing = await reader.get(MANAGER, root.id)
    assert missing.status == "needs_input" and missing.steps[0].action is None
    async with factory.begin() as session:
        await session.execute(
            update(PurchaseReceiptRow)
            .where(
                PurchaseReceiptRow.tenant_id == MANAGER.tenant_id,
                PurchaseReceiptRow.customer_id == MANAGER.customer_id,
                PurchaseReceiptRow.actor_subject == MANAGER.subject,
                PurchaseReceiptRow.kind == "checkout",
            )
            .values(request_id=root.id)
        )
    paid = await reader.get(MANAGER, root.id)
    assert paid.status == "completed"
    assert paid.steps[0].action is not None and paid.steps[0].action.kind == "navigate"
    async with factory.begin() as session:
        await session.execute(
            update(PaymentRow)
            .where(PaymentRow.order_id == order.order_id)
            .values(
                state="processing",
            )
        )
    running = await reader.get(MANAGER, root.id)
    assert running.status == "running"
    assert running.steps[0].action is not None and running.steps[0].action.kind == "navigate"


@pytest.mark.parametrize("amendment_has_id", [False, True])
async def test_cart_amendment_requires_its_own_generated_proposal_reference(
    factory: async_sessionmaker[AsyncSession],
    service: CatalogManagementService,
    amendment_has_id: bool,
) -> None:
    from ecommerce_agent.commerce.cart_proposals import CartProposalInput
    from ecommerce_agent.commerce.purchasing import CartChange, PurchaseError, scope
    from ecommerce_agent.infrastructure.database.agent_workflows import PostgresWorkflowRepository
    from ecommerce_agent.infrastructure.database.cart_proposals import (
        PostgresCartProposalRepository,
    )
    from tests.integration.commerce.test_purchasing import stocked

    purchasing, product_id = await stocked(factory, service)
    who = scope(MANAGER)
    cart = await purchasing.change_cart(
        who,
        CartChange(
            client_request_id=uuid4(), expected_version=0, product_id=product_id, quantity=1
        ),
        uuid4(),
    )
    root = await saved_plan(factory)
    proposals = PostgresCartProposalRepository(factory)
    old = await proposals.propose(
        who,
        uuid4(),
        uuid4(),
        CartProposalInput(product_id=product_id, quantity=3),
        source_run_id=root.id,
    )
    with pytest.raises(PurchaseError) as rejected:
        await proposals.propose(
            who,
            uuid4(),
            uuid4(),
            CartProposalInput(product_id=product_id, quantity=1),
            source_run_id=root.id,
        )
    assert rejected.value.code == "INVALID_PURCHASE"

    new_id = None
    new_digest = None
    if amendment_has_id:
        await purchasing.change_cart(
            who,
            CartChange(
                client_request_id=uuid4(),
                expected_version=cart.version,
                product_id=product_id,
                quantity=2,
            ),
            uuid4(),
        )
        new = await proposals.propose(
            who,
            uuid4(),
            uuid4(),
            CartProposalInput(product_id=product_id, quantity=1),
            source_run_id=root.id,
        )
        new_id, new_digest = new.proposal_id, new.digest
    await saved_plan(
        factory,
        root=root.id,
        steps=(
            WorkflowStep(
                id="cart",
                kind="cart_change",
                title="原购物车提案",
                status="needs_confirmation",
                target=UiEntity(kind="product", id=product_id),
                proposal=WorkflowProposal(kind="cart", proposal_id=old.proposal_id),
            ),
            WorkflowStep(
                id="cart-amendment",
                kind="cart_change",
                title="修正购物车数量为1",
                status="needs_confirmation" if amendment_has_id else "needs_input",
                target=UiEntity(kind="product", id=product_id),
                proposal=WorkflowProposal(kind="cart", proposal_id=new_id) if new_id else None,
            ),
        ),
    )
    reader = PostgresWorkflowRepository(factory)
    projected = await reader.get(MANAGER, root.id)
    original, amendment = projected.steps
    assert original.status == "needs_confirmation"
    assert original.proposal is not None and original.proposal.proposal_id == old.proposal_id
    if new_id is None:
        assert projected.status == "needs_input" and amendment.status == "needs_input"
        assert amendment.proposal is None
        assert amendment.action is not None and amendment.action.kind == "resume"
        assert (await purchasing.cart(who)).items[0].quantity == 1
    else:
        assert amendment.status == "needs_confirmation"
        assert amendment.proposal is not None and amendment.proposal.proposal_id == new_id
        assert new_digest is not None
        await proposals.confirm(who, new_id, new_digest)
        completed = await reader.get(MANAGER, root.id)
        assert completed.steps[1].status == "completed"
        assert completed.steps[1].proposal is not None
        assert completed.steps[1].proposal.proposal_id == new_id
        assert completed.steps[0].proposal is not None
        assert completed.steps[0].proposal.proposal_id == old.proposal_id
        assert (await purchasing.cart(who)).items[0].quantity == 1
