import asyncio
import logging
import os
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import AsyncExitStack, asynccontextmanager, suppress
from dataclasses import replace
from pathlib import Path
from typing import NoReturn
from uuid import UUID

import httpx
from fastapi import FastAPI
from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import ArgumentError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine

from ecommerce_agent.agent.application.persistent import PersistentAgentChatService
from ecommerce_agent.agent.application.service import AgentChatService
from ecommerce_agent.agent.models.contracts import ModelProvider
from ecommerce_agent.agent.runtime.context import ContextBuilder
from ecommerce_agent.agent.runtime.contracts import AgentRuntimeOptions
from ecommerce_agent.agent.runtime.runtime import AgentRuntime
from ecommerce_agent.api.app import create_http_app
from ecommerce_agent.api.commerce_web import install_commerce_web, validate_web_directory
from ecommerce_agent.api.dependencies import (
    ActorResolver,
    ApiDependencies,
    BearerActorResolver,
    StaticActorResolver,
    clear_api_dependencies,
    install_api_dependencies,
)
from ecommerce_agent.api.identity import BrowserActorResolver
from ecommerce_agent.commerce.aftersales_service import AfterSaleService
from ecommerce_agent.commerce.agent_workflows import WorkflowService
from ecommerce_agent.commerce.application import CatalogManagementService
from ecommerce_agent.commerce.assets import ImageAssetService
from ecommerce_agent.commerce.cart_proposals import CartProposalService
from ecommerce_agent.commerce.dispatch_proposals import DispatchProposalService
from ecommerce_agent.commerce.fulfillment import FulfillmentService
from ecommerce_agent.commerce.image_jobs import ImageJobService
from ecommerce_agent.commerce.image_proposals import ImageProposalService
from ecommerce_agent.commerce.payment_reviews import PaymentReviewService
from ecommerce_agent.commerce.payment_service import PaymentService
from ecommerce_agent.commerce.proposals import CatalogProposalService
from ecommerce_agent.commerce.purchasing import PurchasingService
from ecommerce_agent.commerce.reconciliations import ReconciliationService
from ecommerce_agent.commerce.refund_notification_service import RefundNotificationService
from ecommerce_agent.commerce.refund_reviews import ManagedRefundLookupService, RefundReviewService
from ecommerce_agent.commerce.storefront import StorefrontService
from ecommerce_agent.core.readiness import ReadinessProbe
from ecommerce_agent.core.settings import AppEnvironment, Settings
from ecommerce_agent.identity.contracts import IdentityError
from ecommerce_agent.identity.service import BrowserIdentityService
from ecommerce_agent.infrastructure.auth.browser_configuration import browser_identity_configuration
from ecommerce_agent.infrastructure.auth.jwt_verifier import (
    JwtTokenVerifier,
    jwt_verification_options_from_settings,
)
from ecommerce_agent.infrastructure.auth.openid_provider import OpenIdAuthorizationProvider
from ecommerce_agent.infrastructure.database.address_book import PostgresAddressBook
from ecommerce_agent.infrastructure.database.aftersales import PostgresAfterSaleRepository
from ecommerce_agent.infrastructure.database.agent_workflows import PostgresWorkflowRepository
from ecommerce_agent.infrastructure.database.browser_identity import PostgresBrowserIdentityStore
from ecommerce_agent.infrastructure.database.cart_proposals import PostgresCartProposalRepository
from ecommerce_agent.infrastructure.database.catalog_proposals import (
    PostgresCatalogProposalRepository,
)
from ecommerce_agent.infrastructure.database.dispatch_proposals import (
    PostgresDispatchProposalRepository,
)
from ecommerce_agent.infrastructure.database.execution_steps import PostgresStepStore
from ecommerce_agent.infrastructure.database.fulfillment import PostgresFulfillmentRepository
from ecommerce_agent.infrastructure.database.image_assets import PostgresImageAssetRepository
from ecommerce_agent.infrastructure.database.image_jobs import PostgresImageJobRepository
from ecommerce_agent.infrastructure.database.image_proposals import PostgresImageProposalRepository
from ecommerce_agent.infrastructure.database.merchant_overview import PostgresMerchantOverview
from ecommerce_agent.infrastructure.database.models import AgentRunRow
from ecommerce_agent.infrastructure.database.payment_reviews import PostgresPaymentReviewRepository
from ecommerce_agent.infrastructure.database.payments import PostgresPaymentRepository
from ecommerce_agent.infrastructure.database.purchasing import PostgresPurchasingRepository
from ecommerce_agent.infrastructure.database.readiness import PostgresReadinessProbe
from ecommerce_agent.infrastructure.database.reconciliation_reviews import (
    PostgresReconciliationReviewRepository,
)
from ecommerce_agent.infrastructure.database.reconciliations import PostgresReconciliationRepository
from ecommerce_agent.infrastructure.database.recovery import ensure_recovery_released
from ecommerce_agent.infrastructure.database.refund_notifications import (
    PostgresRefundNotificationRepository,
)
from ecommerce_agent.infrastructure.database.refund_reviews import PostgresRefundReviewRepository
from ecommerce_agent.infrastructure.database.run_proposals import PostgresRunProposals
from ecommerce_agent.infrastructure.database.session import (
    DatabaseOptions,
    build_async_engine,
    build_session_factory,
)
from ecommerce_agent.infrastructure.database.session_store import PostgresSessionStore
from ecommerce_agent.infrastructure.mcp.http import install_task_mcp
from ecommerce_agent.infrastructure.media.configuration import private_image_directory
from ecommerce_agent.infrastructure.media.files import FileBlobStore
from ecommerce_agent.infrastructure.media.generated import GeneratedImageVerifier
from ecommerce_agent.infrastructure.media.raster import PillowUploadNormalizer
from ecommerce_agent.infrastructure.models.openai_images import (
    OpenAIImagesOptions,
    OpenAIImagesProvider,
)
from ecommerce_agent.infrastructure.models.openai_responses import (
    OpenAIResponsesModelProvider,
    OpenAIResponsesOptions,
)
from ecommerce_agent.infrastructure.otlp import SafeOtlpHttpExporter
from ecommerce_agent.infrastructure.payments import WechatPayProvider
from ecommerce_agent.infrastructure.payments.configuration import payment_options
from ecommerce_agent.infrastructure.payments.wechatpay_bills import WechatTradeBillProvider
from ecommerce_agent.infrastructure.payments.wechatpay_refunds import WechatRefundProvider
from ecommerce_agent.infrastructure.telemetry import OtelTelemetry
from ecommerce_agent.modules.catalog.adapters.sqlalchemy_commands import (
    SqlAlchemyCatalogManagementRepository,
)
from ecommerce_agent.modules.catalog.adapters.sqlalchemy_repository import (
    SqlAlchemyCatalogQueryRepository,
)
from ecommerce_agent.modules.catalog.adapters.sqlalchemy_storefront import (
    SqlAlchemyStorefrontRepository,
)
from ecommerce_agent.modules.catalog.queries import CatalogQueryService
from ecommerce_agent.modules.ordering.adapters.sqlalchemy_repository import (
    SqlAlchemyOrderQueryRepository,
)
from ecommerce_agent.modules.ordering.queries import OrderQueryService
from ecommerce_agent.observability.logging import configure_logging
from ecommerce_agent.observability.telemetry import SpanName, Telemetry
from ecommerce_agent.operations.checkpoints.contracts import CheckpointError
from ecommerce_agent.security.actor import ActorContext
from ecommerce_agent.sessions.errors import SessionStoreError
from ecommerce_agent.sessions.limits import ResourceLimits
from ecommerce_agent.sessions.ports import SessionStore
from ecommerce_agent.tools.adapters.get_cart import GetCartTool
from ecommerce_agent.tools.adapters.get_managed_order import GetManagedOrderTool
from ecommerce_agent.tools.adapters.get_managed_product import GetManagedProductTool
from ecommerce_agent.tools.adapters.get_managed_refund import GetManagedRefundTool
from ecommerce_agent.tools.adapters.get_order import GetOrderTool
from ecommerce_agent.tools.adapters.get_order_status import GetOrderStatusTool
from ecommerce_agent.tools.adapters.get_product_detail import GetProductDetailTool
from ecommerce_agent.tools.adapters.list_managed_orders import ListManagedOrdersTool
from ecommerce_agent.tools.adapters.list_managed_products import ListManagedProductsTool
from ecommerce_agent.tools.adapters.propose_cart_change import ProposeCartChangeTool
from ecommerce_agent.tools.adapters.propose_catalog_change import ProposeCatalogChangeTool
from ecommerce_agent.tools.adapters.propose_image_task import ProposeImageTaskTool
from ecommerce_agent.tools.adapters.propose_order_dispatch import ProposeOrderDispatchTool
from ecommerce_agent.tools.adapters.propose_order_dispatch_batch import (
    ProposeOrderDispatchBatchTool,
)
from ecommerce_agent.tools.adapters.search_products import SearchProductsTool
from ecommerce_agent.tools.contracts import ExecutableTool, ToolContext, ToolDefinition
from ecommerce_agent.tools.executor import ToolExecutor, ToolExecutorOptions
from ecommerce_agent.tools.registry import ToolRegistry

_OPENAI_HTTP_SAFEGUARD_SECONDS = 5.0
_OWNED_CLEANUP_TASK_NAME = "ecommerce-agent-owned-cleanup"
_MAX_PERSISTENT_SUBJECT_LENGTH = 256
_MAX_PERSISTENT_ANSWER_BYTES = 32_768
_LIFECYCLE_STAGES = frozenset({
    "engine", "recovery_guard", "model_client", "jwks_client", "telemetry_client",
    "telemetry", "readiness", "identity", "dependencies", "payment", "images",
    "run_recovery", "business_workers", "agent_workers", "serving", "shutdown", "unknown",
})
_LIFECYCLE_FAILURE_CATEGORIES = frozenset({
    "timeout", "database", "recovery", "identity", "transport", "io", "unexpected",
})

type _AsyncCleanup = Callable[[], Awaitable[None]]


class BootstrapConfigurationError(ValueError):
    """Sanitized application construction failure."""


def _configuration_error(message: str) -> NoReturn:
    raise BootstrapConfigurationError(message)


def _lifecycle_failure_category(error: Exception) -> str:
    if isinstance(error, TimeoutError):
        return "timeout"
    if isinstance(error, (SQLAlchemyError, SessionStoreError)):
        return "database"
    if isinstance(error, CheckpointError):
        return "recovery"
    if isinstance(error, IdentityError):
        return "identity"
    if isinstance(error, httpx.HTTPError):
        return "transport"
    if isinstance(error, OSError):
        return "io"
    return "unexpected"


def _production_lifecycle_error(
    *, stage: str = "unknown", category: str = "unexpected",
) -> NoReturn:
    # contextlib can throw a server lifecycle-body failure into our generator
    # while that exception is still active in its caller. Clear the newly raised
    # error before bare re-raise, so that ambient context is not retained either.
    try:
        error = BootstrapConfigurationError("Production lifecycle failed.")
        safe_stage = stage if type(stage) is str and stage in _LIFECYCLE_STAGES else "unknown"
        safe_category = category if (
            type(category) is str and category in _LIFECYCLE_FAILURE_CATEGORIES
        ) else "unexpected"
        error.add_note(f"lifecycle_stage={safe_stage}; failure_category={safe_category}")
        raise error from None
    except BootstrapConfigurationError as error:
        error.__context__ = None
        raise


async def _invoke_cleanup(cleanup: _AsyncCleanup) -> None:
    await cleanup()


def _append_exception_context(
    exception: BaseException,
    context: BaseException,
) -> None:
    exception_chain: set[int] = set()
    tail = exception
    while True:
        if tail is context or id(tail) in exception_chain:
            return
        exception_chain.add(id(tail))
        next_context = tail.__context__
        if next_context is None:
            break
        tail = next_context

    context_chain: set[int] = set()
    current_context: BaseException | None = context
    while current_context is not None:
        context_id = id(current_context)
        if context_id in exception_chain or context_id in context_chain:
            return
        context_chain.add(context_id)
        current_context = current_context.__context__

    tail.__context__ = context


async def _run_owned_cleanup(cleanup: _AsyncCleanup) -> None:
    cleanup_task = asyncio.create_task(
        _invoke_cleanup(cleanup),
        name=_OWNED_CLEANUP_TASK_NAME,
    )
    pending_cancellation: asyncio.CancelledError | None = None

    while not cleanup_task.done():
        try:
            await asyncio.wait((cleanup_task,))
        except asyncio.CancelledError as cancellation:
            if pending_cancellation is None:
                pending_cancellation = cancellation

    if pending_cancellation is None:
        cleanup_task.result()
        return

    try:
        cleanup_task.result()
    except BaseException as cleanup_error:
        _append_exception_context(cleanup_error, pending_cancellation)
        raise
    raise pending_cancellation


def _database_options(settings: Settings) -> DatabaseOptions:
    configured_url = settings.database_url
    if configured_url is None:
        _configuration_error("Database URL is required.")
    database_url = configured_url.get_secret_value()
    parsed: URL | None = None
    with suppress(ArgumentError, TypeError, ValueError):
        parsed = make_url(database_url)
    if parsed is None:
        _configuration_error("Database URL must be a valid postgresql+asyncpg URL.")
    if parsed.drivername != "postgresql+asyncpg":
        _configuration_error("Database URL must be a valid postgresql+asyncpg URL.")
    return DatabaseOptions(
        url=database_url,
        pool_size=settings.database_pool_size,
        max_overflow=settings.database_max_overflow,
        pool_timeout_seconds=settings.database_pool_timeout_seconds,
        pool_recycle_seconds=settings.database_pool_recycle_seconds,
    )


def _runtime_options(settings: Settings) -> AgentRuntimeOptions:
    return AgentRuntimeOptions(
        max_steps=settings.agent_max_steps,
        max_tool_calls=settings.agent_max_tool_calls,
        run_timeout_seconds=settings.agent_run_timeout_seconds,
        model_timeout_seconds=settings.agent_model_timeout_seconds,
        max_answer_bytes=settings.agent_max_answer_bytes,
        max_input_bytes=settings.agent_max_input_bytes,
        merchant_strategy=settings.agent_merchant_strategy,
        constraint_memory=settings.agent_constraint_memory,
        max_reserved_tokens=settings.agent_max_reserved_tokens,
        model_output_reserve=settings.openai_max_output_tokens,
        conversation_enabled=settings.agent_conversation_enabled,
        shopping_dialogue_v2_enabled=settings.agent_shopping_dialogue_v2_enabled,
        shopping_decision_version=2 if settings.agent_shopping_dialogue_v2_enabled else 1,
    )


def _resource_limits(settings: Settings, *, demo: bool = False) -> ResourceLimits:
    deterministic_demo = demo and settings.demo_provider != "openai"
    tenant_daily = settings.agent_tenant_daily_tokens
    owner_daily = settings.agent_owner_daily_tokens
    if deterministic_demo:
        if "agent_tenant_daily_tokens" not in settings.model_fields_set:
            tenant_daily = 1_000_000_000
        if "agent_owner_daily_tokens" not in settings.model_fields_set:
            owner_daily = 1_000_000_000
    return ResourceLimits(
        tenant_concurrency=settings.agent_tenant_concurrency,
        owner_concurrency=settings.agent_owner_concurrency,
        tenant_requests_per_minute=settings.agent_tenant_requests_per_minute,
        owner_requests_per_minute=settings.agent_owner_requests_per_minute,
        tenant_daily_tokens=tenant_daily,
        owner_daily_tokens=owner_daily,
        reservation_tokens=settings.agent_max_steps
        * (2 * settings.agent_max_input_bytes + 16384 + settings.openai_max_output_tokens),
    )


def _tool_options(settings: Settings) -> ToolExecutorOptions:
    return ToolExecutorOptions(
        timeout_seconds=settings.tool_timeout_seconds,
        max_result_bytes=settings.tool_max_result_bytes,
    )


def _require_production_configuration(settings: Settings) -> None:
    if settings.environment is not AppEnvironment.PRODUCTION:
        _configuration_error("Production entrypoint requires production environment.")
    if settings.development_tenant_id is not None or settings.development_customer_id is not None:
        _configuration_error("Development static identity settings are not allowed in production.")
    if (
        settings.auth_issuer is None
        or settings.auth_audience is None
        or settings.auth_jwks_url is None
    ):
        _configuration_error("OIDC configuration is required.")
    if settings.auth_max_subject_length > _MAX_PERSISTENT_SUBJECT_LENGTH:
        _configuration_error("Production subject length exceeds persistent session storage bounds.")
    if settings.agent_max_answer_bytes > _MAX_PERSISTENT_ANSWER_BYTES:
        _configuration_error(
            "Production answer size exceeds persistent conversation storage bounds."
        )


def _openai_options(settings: Settings) -> OpenAIResponsesOptions:
    api_key = settings.openai_api_key
    if api_key is None or not api_key.get_secret_value().strip():
        _configuration_error("OpenAI API key is required.")
    model = settings.openai_model
    if model is None or not model.strip():
        _configuration_error("OpenAI model is required.")
    options: OpenAIResponsesOptions | None = None
    with suppress(ValidationError):
        options = OpenAIResponsesOptions(
            api_key=api_key,
            model=model,
            max_output_tokens=settings.openai_max_output_tokens,
            max_input_bytes=settings.agent_max_input_bytes,
            max_response_bytes=settings.openai_max_response_bytes,
        )
    if options is None:
        _configuration_error("OpenAI configuration is invalid.")
    return options


def _build_openai_http_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(
        verify=True,
        follow_redirects=False,
        timeout=httpx.Timeout(
            connect=_OPENAI_HTTP_SAFEGUARD_SECONDS,
            pool=_OPENAI_HTTP_SAFEGUARD_SECONDS,
            write=_OPENAI_HTTP_SAFEGUARD_SECONDS,
            read=None,
        ),
    )


def _build_jwks_http_client(*, timeout_seconds: float) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        verify=True,
        follow_redirects=False,
        timeout=httpx.Timeout(timeout_seconds),
        trust_env=False,
    )


def _build_otlp_http_client() -> httpx.Client:
    return httpx.Client(
        verify=True,
        follow_redirects=False,
        timeout=httpx.Timeout(2.0),
        trust_env=False,
    )


def _resolve_actor_resolver(
    settings: Settings,
    explicit: ActorResolver | None,
) -> ActorResolver:
    if settings.environment is AppEnvironment.PRODUCTION:
        if explicit is None:
            _configuration_error("An explicit Actor resolver is required in production.")
        if isinstance(explicit, StaticActorResolver):
            _configuration_error("Static Actor resolver is not allowed in production.")
        return explicit
    if explicit is not None:
        return explicit
    tenant_id = settings.development_tenant_id
    customer_id = settings.development_customer_id
    if tenant_id is None or customer_id is None:
        _configuration_error(
            "Development tenant and customer IDs are required without an Actor resolver."
        )
    return StaticActorResolver(
        ActorContext(
            tenant_id=tenant_id,
            customer_id=customer_id,
        )
    )


def _compose_api_dependencies(
    *,
    engine: AsyncEngine,
    model_provider: ModelProvider,
    actor_resolver: ActorResolver,
    runtime_options: AgentRuntimeOptions,
    tool_options: ToolExecutorOptions,
    readiness_probe: ReadinessProbe,
    store: SessionStore | None = None,
    telemetry: Telemetry | None = None,
    enable_catalog_proposals: bool = False,
    enable_synthetic_dispatch_batch: bool = False,
    image_proposal_model: str | None = None,
    extra_tools: tuple[ExecutableTool, ...] = (),
    system_prompt: str | None = None,
    terminal_tool_answers: Mapping[str, str] | None = None,
    task_tool_filter: bool = True,
    auto_task_routing: bool = True,
    registry_tool_filter: Callable[[ToolDefinition], bool] | None = None,
    tool_policy_version: str | None = None,
) -> ApiDependencies:
    session_factory = build_session_factory(engine)
    workflows = WorkflowService(PostgresWorkflowRepository(session_factory))
    refund_lookup = ManagedRefundLookupService(PostgresRefundReviewRepository(session_factory))
    repository = SqlAlchemyOrderQueryRepository(session_factory)
    order_queries = OrderQueryService(repository)
    catalog_repository = SqlAlchemyCatalogQueryRepository(session_factory)
    catalog_queries = CatalogQueryService(catalog_repository)
    catalog_management = CatalogManagementService(
        SqlAlchemyCatalogManagementRepository(session_factory)
    )
    proposals = (
        CatalogProposalService(PostgresCatalogProposalRepository(session_factory))
        if enable_catalog_proposals
        else None
    )
    image_proposals = (
        ImageProposalService(
            PostgresImageProposalRepository(session_factory), model=image_proposal_model
        )
        if image_proposal_model is not None
        else None
    )
    fulfillment = FulfillmentService(PostgresFulfillmentRepository(session_factory))
    purchasing = PurchasingService(PostgresPurchasingRepository(session_factory))
    cart_proposals = (
        CartProposalService(PostgresCartProposalRepository(session_factory))
        if enable_catalog_proposals
        else None
    )
    dispatch_proposals = (
        DispatchProposalService(PostgresDispatchProposalRepository(session_factory))
        if enable_catalog_proposals
        else None
    )
    from ecommerce_agent.commerce.agent_aftersales import AfterSaleContextInput, PolicySearch
    from ecommerce_agent.commerce.customer_orders import CustomerOrderService, CustomerOrdersQuery
    from ecommerce_agent.commerce.purchasing import scope
    from ecommerce_agent.commerce.shopping import CompareProducts, ProductFilter, PurchasePlan
    from ecommerce_agent.infrastructure.database.agent_aftersales import (
        AgentAfterSaleService,
        PolicyService,
    )
    from ecommerce_agent.infrastructure.database.agent_shopping import AgentShoppingService
    from ecommerce_agent.infrastructure.database.merchant_overview import PostgresMerchantOverview
    from ecommerce_agent.tools.adapters.prepare_aftersales import PrepareAfterSaleTool
    from ecommerce_agent.tools.adapters.task_query import TaskQueryTool

    policies = PolicyService(session_factory)
    agent_aftersales = AgentAfterSaleService(session_factory)

    overview = PostgresMerchantOverview(session_factory)
    from ecommerce_agent.commerce.merchant_overview import MerchantOverview, MerchantOverviewInput

    async def read_overview(actor: ActorContext, args: MerchantOverviewInput) -> MerchantOverview:
        return await overview.read(scope(actor))

    shopping = AgentShoppingService(session_factory)
    customer_orders = CustomerOrderService(PostgresPurchasingRepository(session_factory))
    task_tools: tuple[ExecutableTool, ...] = (
        (
            TaskQueryTool(
                "search_products_filtered",
                (
                    "Filter current published products by name/SKU/description, price, stock, "
                    "sourced wearing style, weight, battery and use case. "
                    "Hard unknown specifications "
                    "do not match; excluded_wearing_styles supports negative preferences. "
                    "Use a product keyword, not a whole sentence. Stock is not reserved."
                ),
                ProductFilter,
                shopping.search,
            ),
            TaskQueryTool(
                "compare_products",
                (
                    "Compare current real product fields, versions and available "
                    "quantities. Unknown compatibility must be clarified."
                ),
                CompareProducts,
                shopping.compare,
            ),
            TaskQueryTool(
                "quote_purchase_plan",
                (
                    "Calculate an integer merchandise subtotal and stock check. S"
                    "hipping, discounts and total are unknown; no stock reservati"
                    "on or payment."
                ),
                PurchasePlan,
                shopping.quote,
            ),
            TaskQueryTool(
                "search_policy",
                (
                    "Read current merchant-published policies by keyword, source "
                    "and version. Historical-order applicability may need manual "
                    "review."
                ),
                PolicySearch,
                policies.search,
            ),
            TaskQueryTool(
                "get_aftersales_context",
                (
                    "Read only the owned order and existing case facts. No refund"
                    " approval or deadlines are inferred."
                ),
                AfterSaleContextInput,
                agent_aftersales.context,
            ),
            TaskQueryTool(
                "list_customer_orders",
                "Read this authenticated customer's recent owned orders only, "
                "with bounded pagination. "
                "Show order cards to select an order before preparing aftersales. "
                "Never infer refund eligibility, permission, or completion from this list.",
                CustomerOrdersQuery,
                customer_orders.read,
            ),
            PrepareAfterSaleTool(agent_aftersales),
            GetManagedRefundTool(refund_lookup),
            TaskQueryTool(
                "get_merchant_overview",
                (
                    "Read exact nonfinancial counts of current merchant attention"
                    " queues, with observation time and cap flags."
                ),
                MerchantOverviewInput,
                read_overview,
            ),
        )
        if enable_catalog_proposals
        else ()
    )
    tools: tuple[ExecutableTool, ...] = (
        GetOrderStatusTool(order_queries),
        GetOrderTool(order_queries),
        SearchProductsTool(catalog_queries),
        GetProductDetailTool(catalog_queries),
        *((GetCartTool(purchasing),) if enable_catalog_proposals else ()),
        *((ProposeCartChangeTool(cart_proposals),) if cart_proposals is not None else ()),
        *(
            (ListManagedOrdersTool(fulfillment), GetManagedOrderTool(fulfillment),
             ProposeOrderDispatchTool(dispatch_proposals))
            if dispatch_proposals is not None
            else ()
        ),
        *(
            (ProposeOrderDispatchBatchTool(dispatch_proposals),)
            if enable_synthetic_dispatch_batch and dispatch_proposals is not None
            else ()
        ),
        *((ProposeImageTaskTool(image_proposals),) if image_proposals is not None else ()),
        *(
            (
                ListManagedProductsTool(catalog_management),
                GetManagedProductTool(catalog_management),
                ProposeCatalogChangeTool(proposals),
            )
            if proposals is not None
            else ()
        ),
        *task_tools,
        *extra_tools,
    )
    registry = ToolRegistry(
        tool
        for tool in tools
        if registry_tool_filter is None or registry_tool_filter(tool.definition)
    )

    async def task_authorizer(context: ToolContext) -> bool:
        return (await catalog_management.access(actor=context.actor)).role is not None

    async def source_authorizer(context: ToolContext, run_id: UUID) -> bool:
        async with session_factory() as session:
            return bool(
                await session.scalar(
                    select(AgentRunRow.id).where(
                        AgentRunRow.id == run_id,
                        AgentRunRow.tenant_id == context.actor.tenant_id,
                        AgentRunRow.customer_id == context.actor.customer_id,
                        AgentRunRow.actor_subject == context.actor.subject,
                        AgentRunRow.task_mode == context.task_mode,
                        AgentRunRow.status == "running",
                        AgentRunRow.cancel_requested.is_(False),
                        AgentRunRow.execution_deadline_at > func.clock_timestamp(),
                    )
                )
            )

    executor = ToolExecutor(
        registry,
        tool_options,
        telemetry=telemetry,
        task_authorizer=task_authorizer,
        filter_task_definitions=task_tool_filter,
        proposal_source_authorizer=source_authorizer,
        policy_version=tool_policy_version,
    )
    runtime = AgentRuntime(
        model_provider=model_provider,
        context_builder=ContextBuilder(
            system_prompt, task_memory_enabled=runtime_options.constraint_memory
        )
        if system_prompt
        else ContextBuilder(task_memory_enabled=runtime_options.constraint_memory),
        tool_executor=executor,
        options=runtime_options,
        telemetry=telemetry,
        terminal_tool_answers=terminal_tool_answers,
    )
    steps = PostgresStepStore(session_factory)
    return ApiDependencies(
        agent_chat_service=AgentChatService(runtime),
        workflow_service=workflows,
        managed_refund_lookup=refund_lookup,
        agent_aftersales=agent_aftersales,
        agent_policies=policies,
        task_executor=executor,
        execution_steps=steps,
        actor_resolver=actor_resolver,
        readiness_probe=readiness_probe,
        catalog_management_service=catalog_management,
        catalog_proposal_service=proposals,
        image_proposal_service=image_proposals,
        purchasing_service=purchasing,
        cart_proposal_service=cart_proposals,
        address_book=PostgresAddressBook(session_factory),
        fulfillment_service=fulfillment,
        dispatch_proposal_service=dispatch_proposals,
        storefront_service=StorefrontService(SqlAlchemyStorefrontRepository(session_factory)),
        persistent_chat_service=(
            PersistentAgentChatService(
                runtime,
                store,
                telemetry=telemetry,
                require_verified_subject=True,
                step_store=steps,
                auto_task_routing=auto_task_routing,
                workflow_reader=workflows,
            )
            if store is not None
            else None
        ),
        telemetry=telemetry,
    )


def create_app(
    *,
    settings: Settings,
    model_provider: ModelProvider,
    actor_resolver: ActorResolver | None = None,
) -> FastAPI:
    database_options = _database_options(settings)
    resolved_actor = _resolve_actor_resolver(settings, actor_resolver)
    runtime_options = _runtime_options(settings)
    tool_options = _tool_options(settings)
    configure_logging(settings.log_level)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        async with AsyncExitStack() as stack:
            engine = build_async_engine(database_options)
            stack.push_async_callback(_run_owned_cleanup, engine.dispose)
            await ensure_recovery_released(engine)
            readiness_probe = PostgresReadinessProbe(
                engine=engine,
                timeout_seconds=settings.database_readiness_timeout_seconds,
            )
            stack.push_async_callback(_run_owned_cleanup, readiness_probe.aclose)
            dependencies = _compose_api_dependencies(
                engine=engine,
                model_provider=model_provider,
                actor_resolver=resolved_actor,
                runtime_options=runtime_options,
                task_tool_filter=settings.agent_task_tool_filter,
                tool_options=tool_options,
                readiness_probe=readiness_probe,
            )
            stack.callback(clear_api_dependencies, app)
            install_api_dependencies(app, dependencies)
            yield

    return _with_task_mcp(create_http_app(app_name=settings.app_name, lifespan=lifespan), settings)


def create_openai_app(*, settings: Settings) -> FastAPI:
    if settings.environment is AppEnvironment.PRODUCTION:
        _configuration_error("Configured OpenAI application is not available in production.")
    database_options = _database_options(settings)
    resolved_actor = _resolve_actor_resolver(settings, None)
    runtime_options = _runtime_options(settings)
    tool_options = _tool_options(settings)
    openai_options = _openai_options(settings)
    configure_logging(settings.log_level)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        async with AsyncExitStack() as stack:
            engine = build_async_engine(database_options)
            stack.push_async_callback(_run_owned_cleanup, engine.dispose)
            await ensure_recovery_released(engine)
            client = _build_openai_http_client()
            stack.push_async_callback(_run_owned_cleanup, client.aclose)
            readiness_probe = PostgresReadinessProbe(
                engine=engine,
                timeout_seconds=settings.database_readiness_timeout_seconds,
            )
            stack.push_async_callback(_run_owned_cleanup, readiness_probe.aclose)
            model_provider = OpenAIResponsesModelProvider(
                client=client,
                options=openai_options,
            )
            dependencies = _compose_api_dependencies(
                engine=engine,
                model_provider=model_provider,
                actor_resolver=resolved_actor,
                runtime_options=runtime_options,
                task_tool_filter=settings.agent_task_tool_filter,
                tool_options=tool_options,
                readiness_probe=readiness_probe,
            )
            stack.callback(clear_api_dependencies, app)
            install_api_dependencies(app, dependencies)
            yield

    return _with_task_mcp(create_http_app(app_name=settings.app_name, lifespan=lifespan), settings)


def create_production_app(*, settings: Settings) -> FastAPI:
    """Create the production-only composition root without creating resources.

    Concrete I/O resources are intentionally scoped to every FastAPI lifespan.
    The development factories above retain their injected-resource ownership
    contract: this factory has no resolver or provider override escape hatch.
    """

    _require_production_configuration(settings)
    database_options = _database_options(settings)
    runtime_options = _runtime_options(settings)
    tool_options = _tool_options(settings)
    openai_options = _openai_options(settings)
    jwt_options = None
    with suppress(ValueError):
        jwt_options = jwt_verification_options_from_settings(settings)
    if jwt_options is None:
        _configuration_error("OIDC configuration is invalid.")
    browser_config = None
    browser_config_valid = False
    with suppress(ValueError):
        browser_config = browser_identity_configuration(settings)
        browser_config_valid = True
    if not browser_config_valid:
        _configuration_error("Browser identity configuration is invalid.")
    web_directory = None
    if settings.web_static_dir is not None:
        with suppress(ValueError, OSError):
            web_directory = validate_web_directory(settings.web_static_dir)
        if web_directory is None or browser_config is None:
            _configuration_error("Production web configuration is invalid.")
    image_directory = None
    if settings.image_storage_dir is not None:
        with suppress(ValueError, OSError):
            image_directory = private_image_directory(
                settings.image_storage_dir,
                tuple(
                    value
                    for value in (settings.web_static_dir, settings.demo_static_dir)
                    if value is not None
                ),
            )
        if image_directory is None:
            _configuration_error("Private image storage configuration is invalid.")
    image_options = None
    image_key = settings.openai_images_api_key or settings.openai_api_key
    if settings.openai_images_model is not None or settings.openai_images_api_key is not None:
        with suppress(ValueError):
            if (
                settings.openai_images_model is not None
                and image_directory is not None
                and image_key is not None
            ):
                image_options = OpenAIImagesOptions(
                    model=settings.openai_images_model, api_key=image_key
                )
        if image_options is None:
            _configuration_error("Image model configuration is invalid.")
    payment_config = None
    payment_config_valid = False
    with suppress(ValueError):
        payment_config = payment_options(settings)
        payment_config_valid = True
    if not payment_config_valid:
        _configuration_error("Payment configuration is invalid.")
    configure_logging(settings.log_level, production_safe=True)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        failed = False
        stage = "engine"
        failure_category = "unexpected"
        try:
            async with AsyncExitStack() as stack:
                engine = build_async_engine(database_options)
                stack.push_async_callback(_run_owned_cleanup, engine.dispose)
                stage = "recovery_guard"
                await ensure_recovery_released(engine)

                stage = "model_client"
                model_client = _build_openai_http_client()
                stack.push_async_callback(_run_owned_cleanup, model_client.aclose)
                stage = "jwks_client"
                jwks_client = _build_jwks_http_client(
                    timeout_seconds=settings.auth_jwks_timeout_seconds
                )
                stack.push_async_callback(_run_owned_cleanup, jwks_client.aclose)

                otlp_client: httpx.Client | None = None
                exporter: SafeOtlpHttpExporter | None = None
                if settings.telemetry_otlp_endpoint is not None:
                    stage = "telemetry_client"
                    otlp_client = _build_otlp_http_client()
                    stack.push_async_callback(
                        _run_owned_cleanup,
                        lambda: asyncio.to_thread(otlp_client.close),
                    )
                    exporter = SafeOtlpHttpExporter(
                        client=otlp_client,
                        endpoint=settings.telemetry_otlp_endpoint,
                    )
                stage = "telemetry"
                telemetry = OtelTelemetry(exporter=exporter, batch_export=True)
                stack.push_async_callback(_run_owned_cleanup, telemetry.aclose)

                stage = "readiness"
                readiness_probe = PostgresReadinessProbe(
                    engine=engine,
                    timeout_seconds=settings.database_readiness_timeout_seconds,
                )
                stack.push_async_callback(_run_owned_cleanup, readiness_probe.aclose)
                session_factory = build_session_factory(engine)
                store = PostgresSessionStore(
                    session_factory,
                    run_timeout_seconds=settings.agent_run_timeout_seconds,
                    transaction_timeout_seconds=settings.session_database_timeout_seconds,
                    limits=_resource_limits(settings),
                )
                stage = "identity"
                verifier = JwtTokenVerifier(client=jwks_client, options=jwt_options)
                stack.push_async_callback(_run_owned_cleanup, verifier.aclose)
                bearer_resolver = BearerActorResolver(
                    verifier=verifier,
                    max_token_bytes=settings.auth_max_token_bytes,
                )
                actor_resolver: ActorResolver = bearer_resolver
                browser_service: BrowserIdentityService | None = None
                if browser_config is not None:
                    oidc_client = _build_oidc_http_client()
                    stack.push_async_callback(_run_owned_cleanup, oidc_client.aclose)
                    id_verifier = JwtTokenVerifier(
                        client=jwks_client,
                        options=replace(jwt_options, audience=browser_config.client.client_id),
                    )
                    stack.push_async_callback(_run_owned_cleanup, id_verifier.aclose)
                    browser_store = PostgresBrowserIdentityStore(session_factory)
                    await browser_store.cleanup_expired(limit=1000)
                    browser_service = BrowserIdentityService(
                        browser_store,
                        OpenIdAuthorizationProvider(
                            client=oidc_client,
                            options=browser_config.client,
                            id_verifier=id_verifier,
                            access_verifier=verifier,
                        ),
                        origin=browser_config.origin,
                        csrf_key=browser_config.csrf_key,
                    )
                    actor_resolver = BrowserActorResolver(bearer_resolver, browser_service)
                stage = "dependencies"
                model_provider = OpenAIResponsesModelProvider(
                    client=model_client,
                    options=openai_options,
                )
                dependencies = _compose_api_dependencies(
                    engine=engine,
                    model_provider=model_provider,
                    actor_resolver=actor_resolver,
                    runtime_options=runtime_options,
                    task_tool_filter=settings.agent_task_tool_filter,
                    tool_options=tool_options,
                    readiness_probe=readiness_probe,
                    store=store,
                    telemetry=telemetry,
                    enable_catalog_proposals=True,
                    image_proposal_model=image_options.model if image_options is not None else None,
                )
                if browser_service is not None:
                    dependencies = replace(dependencies, browser_identity_service=browser_service)
                refund_provider = None
                dependencies = replace(
                    dependencies,
                    reconciliation_reviews=PostgresReconciliationReviewRepository(session_factory),
                    merchant_overview=PostgresMerchantOverview(session_factory),
                    run_proposals=PostgresRunProposals(session_factory),
                )
                bill_provider = None
                if payment_config is not None:
                    stage = "payment"
                    payment_client = _build_payment_http_client()
                    stack.push_async_callback(_run_owned_cleanup, payment_client.aclose)
                    payment_provider = WechatPayProvider(payment_client, payment_config)
                    if settings.wechatpay_bill_tenant_id is not None:
                        bill_provider = WechatTradeBillProvider(payment_provider)
                    refund_provider = WechatRefundProvider(
                        payment_provider, notification_url=settings.wechatpay_refund_notify_url
                    )
                    dependencies = replace(
                        dependencies,
                        payment_service=PaymentService(
                            PostgresPaymentRepository(session_factory), payment_provider
                        ),
                    )
                if refund_provider is not None:
                    dependencies = replace(
                        dependencies,
                        refund_notification_service=RefundNotificationService(
                            PostgresRefundNotificationRepository(session_factory), refund_provider
                        ),
                    )
                dependencies = replace(
                    dependencies,
                    refund_review_service=RefundReviewService(
                        PostgresRefundReviewRepository(session_factory), refund_provider
                    ),
                )
                dependencies = replace(
                    dependencies,
                    reconciliation_service=ReconciliationService(
                        PostgresReconciliationRepository(
                            session_factory,
                            tenant_id=settings.wechatpay_bill_tenant_id,
                            provider_key=bill_provider.key if bill_provider else None,
                            account_key=bill_provider.account_key if bill_provider else None,
                        ),
                        bill_provider,
                    ),
                )
                if dependencies.agent_aftersales is not None:
                    dependencies.agent_aftersales.configure_provider(
                        refund_provider.key if refund_provider else None
                    )
                if dependencies.managed_refund_lookup is not None:
                    dependencies.managed_refund_lookup.configure_provider(
                        refund_provider.key if refund_provider else None
                    )
                dependencies = replace(
                    dependencies,
                    aftersales_service=AfterSaleService(
                        PostgresAfterSaleRepository(session_factory), refund_provider
                    ),
                )
                dependencies = replace(
                    dependencies,
                    payment_review_service=PaymentReviewService(
                        PostgresPaymentReviewRepository(session_factory),
                        dependencies.payment_service.provider
                        if dependencies.payment_service is not None
                        else None,
                    ),
                )
                if image_directory is not None:
                    stage = "images"
                    dependencies = replace(
                        dependencies,
                        image_asset_service=ImageAssetService(
                            PostgresImageAssetRepository(session_factory),
                            FileBlobStore(image_directory),
                            PillowUploadNormalizer(),
                        ),
                    )
                    if image_options is not None:
                        image_client = _build_image_http_client()
                        stack.push_async_callback(_run_owned_cleanup, image_client.aclose)
                        image_jobs = ImageJobService(
                            PostgresImageJobRepository(session_factory),
                            FileBlobStore(image_directory),
                            OpenAIImagesProvider(client=image_client, options=image_options),
                            GeneratedImageVerifier(),
                            model=image_options.model,
                        )
                        dependencies = replace(dependencies, image_job_service=image_jobs)
                stage = "run_recovery"
                with telemetry.span(SpanName.DATABASE_PERSISTENCE):
                    await store.interrupt_expired_runs(limit=1_000)
                stack.callback(clear_api_dependencies, app)
                install_api_dependencies(app, dependencies)
                stage = "business_workers"
                if settings.runtime_role in {"all", "business-worker"}:
                    if dependencies.purchasing_service is not None:
                        await stack.enter_async_context(
                            dependencies.purchasing_service.worker(telemetry=telemetry)
                        )
                    if dependencies.payment_service is not None:
                        await stack.enter_async_context(
                            dependencies.payment_service.worker(telemetry=telemetry)
                        )
                    if (
                        dependencies.payment_review_service is not None
                        and dependencies.payment_review_service.provider is not None
                    ):
                        await stack.enter_async_context(
                            dependencies.payment_review_service.worker(telemetry=telemetry)
                        )
                    if dependencies.refund_review_service is not None:
                        await stack.enter_async_context(
                            dependencies.refund_review_service.worker(telemetry=telemetry)
                        )
                    if dependencies.reconciliation_service is not None:
                        await stack.enter_async_context(
                            dependencies.reconciliation_service.worker(telemetry=telemetry)
                        )
                    if dependencies.refund_notification_service is not None:
                        await stack.enter_async_context(
                            dependencies.refund_notification_service.worker(telemetry=telemetry)
                        )
                    if dependencies.aftersales_service is not None:
                        await stack.enter_async_context(
                            dependencies.aftersales_service.worker(telemetry=telemetry)
                        )
                    if dependencies.image_job_service is not None:
                        await stack.enter_async_context(
                            dependencies.image_job_service.workers(telemetry=telemetry)
                        )
                stage = "agent_workers"
                if (
                    settings.runtime_role in {"all", "agent-worker"}
                    and dependencies.persistent_chat_service is not None
                ):
                    await stack.enter_async_context(dependencies.persistent_chat_service.workers())
                stage = "serving"
                yield
                stage = "shutdown"
        except asyncio.CancelledError:
            raise
        except Exception as error:
            failure_category = _lifecycle_failure_category(error)
            failed = True
        if failed:
            _production_lifecycle_error(stage=stage, category=failure_category)

    app = create_http_app(
        app_name=settings.app_name,
        lifespan=lifespan,
        production_safe=True,
    )
    if web_directory is not None and browser_config is not None:
        install_commerce_web(
            app,
            directory=web_directory,
            authorization_endpoint=browser_config.client.authorization_endpoint,
        )
    return _with_task_mcp(app, settings)


def _build_payment_http_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(
        timeout=httpx.Timeout(10),
        follow_redirects=False,
        trust_env=False,
        limits=httpx.Limits(max_connections=8, max_keepalive_connections=4),
    )


def _build_image_http_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(
        timeout=httpx.Timeout(180, connect=5, pool=5),
        follow_redirects=False,
        trust_env=False,
        limits=httpx.Limits(max_connections=2, max_keepalive_connections=2),
    )


def _build_oidc_http_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(
        timeout=httpx.Timeout(10, connect=3, pool=3),
        follow_redirects=False,
        trust_env=False,
        limits=httpx.Limits(max_connections=10, max_keepalive_connections=5),
    )


def _demo_lifecycle_error() -> NoReturn:
    try:
        raise BootstrapConfigurationError("Demo lifecycle failed.") from None
    except BootstrapConfigurationError as error:
        error.__context__ = None
        raise


def create_demo_app(*, settings: Settings) -> FastAPI:
    """Compose the local Demo, owning fresh concrete resources for each lifespan."""
    # Keep Demo code out of the import graph of production composition.
    from ecommerce_agent.api.demo import install_demo_http, validate_static_directory
    from ecommerce_agent.demo.fixtures import DEMO_CUSTOMER, DEMO_SUBJECT, DEMO_TENANT_A
    from ecommerce_agent.demo.provider import DeterministicDemoProvider

    if (
        settings.environment not in {AppEnvironment.DEVELOPMENT, AppEnvironment.DEMO}
        or os.environ.get("APP_ENV", "").strip().lower() == "production"
    ):
        _configuration_error("Demo requires development or demo environment.")
    provider = settings.demo_provider or "deterministic"
    if provider == "deepseek":
        _configuration_error("DeepSeek is available only in the Portfolio Demo entrypoint.")
    if provider == "deterministic" and settings.telemetry_otlp_endpoint is not None:
        _configuration_error("Deterministic Demo does not allow remote telemetry.")
    if settings.agent_max_answer_bytes > _MAX_PERSISTENT_ANSWER_BYTES:
        _configuration_error("Demo answer size exceeds persistent conversation storage bounds.")
    database_options = _database_options(settings)
    runtime_options = _runtime_options(settings)
    tool_options = _tool_options(settings)
    openai_options = _openai_options(settings) if provider == "openai" else None
    directory = (
        Path(settings.demo_static_dir)
        if settings.demo_static_dir is not None
        else Path(__file__).resolve().parents[2] / "frontend" / "dist"
    )
    static_directory: Path | None = None
    with suppress(OSError, ValueError, RuntimeError):
        static_directory = validate_static_directory(directory)
    if static_directory is None:
        _configuration_error("Demo static directory is invalid or not built.")
    actor_resolver = StaticActorResolver(
        ActorContext(
            tenant_id=settings.demo_tenant_id or DEMO_TENANT_A,
            customer_id=settings.demo_customer_id or DEMO_CUSTOMER,
            subject=settings.demo_subject or DEMO_SUBJECT,
        )
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        failed = False
        try:
            configure_logging(settings.log_level, production_safe=True)
            async with AsyncExitStack() as stack:
                engine = build_async_engine(database_options)
                stack.push_async_callback(_run_owned_cleanup, engine.dispose)
                await ensure_recovery_released(engine)
                model_provider: ModelProvider
                if openai_options is not None:
                    client = _build_openai_http_client()
                    stack.push_async_callback(_run_owned_cleanup, client.aclose)
                    model_provider = OpenAIResponsesModelProvider(
                        client=client,
                        options=openai_options,
                    )
                else:
                    model_provider = DeterministicDemoProvider()
                otlp_client: httpx.Client | None = None
                exporter: SafeOtlpHttpExporter | None = None
                if settings.telemetry_otlp_endpoint is not None:
                    otlp_client = _build_otlp_http_client()
                    stack.push_async_callback(
                        _run_owned_cleanup,
                        lambda: asyncio.to_thread(otlp_client.close),
                    )
                    exporter = SafeOtlpHttpExporter(
                        client=otlp_client,
                        endpoint=settings.telemetry_otlp_endpoint,
                    )
                telemetry = OtelTelemetry(exporter=exporter, batch_export=exporter is not None)
                stack.push_async_callback(_run_owned_cleanup, telemetry.aclose)
                readiness_probe = PostgresReadinessProbe(
                    engine=engine,
                    timeout_seconds=settings.database_readiness_timeout_seconds,
                )
                stack.push_async_callback(_run_owned_cleanup, readiness_probe.aclose)
                store = PostgresSessionStore(
                    build_session_factory(engine),
                    run_timeout_seconds=settings.agent_run_timeout_seconds,
                    transaction_timeout_seconds=settings.session_database_timeout_seconds,
                    limits=_resource_limits(settings, demo=True),
                )
                dependencies = _compose_api_dependencies(
                    engine=engine,
                    model_provider=model_provider,
                    actor_resolver=actor_resolver,
                    runtime_options=runtime_options,
                    task_tool_filter=settings.agent_task_tool_filter,
                    auto_task_routing=False,
                    tool_options=tool_options,
                    readiness_probe=readiness_probe,
                    store=store,
                    telemetry=telemetry,
                )
                if not await readiness_probe.check():
                    _configuration_error("Demo database is not ready.")
                # Schema migration and demo fixture seeding remain explicit operations.
                stack.callback(clear_api_dependencies, app)
                install_api_dependencies(app, dependencies)
                if dependencies.persistent_chat_service is not None:
                    await stack.enter_async_context(dependencies.persistent_chat_service.workers())
                logging.getLogger("ecommerce_agent").info(
                    "demo_mode_started",
                    extra={"mode": provider},
                )
                yield
        except asyncio.CancelledError:
            raise
        except Exception:
            failed = True
        if failed:
            _demo_lifecycle_error()

    app = create_http_app(app_name=settings.app_name, lifespan=lifespan, production_safe=True)
    install_demo_http(
        app,
        static_directory=static_directory,
        environment="demo" if settings.environment is AppEnvironment.DEMO else "development",
        provider=provider,
    )
    return _with_task_mcp(app, settings)


def _with_task_mcp(app: FastAPI, settings: Settings) -> FastAPI:
    return install_task_mcp(app) if settings.agent_mcp_enabled else app
