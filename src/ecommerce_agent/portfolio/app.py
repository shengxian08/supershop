"""Composition root for the loopback-only portfolio Demo."""

import asyncio
import logging
import os
import re
from contextlib import AsyncExitStack, asynccontextmanager, suppress
from dataclasses import replace
from pathlib import Path
from typing import Literal, NoReturn

from fastapi import FastAPI
from pydantic import SecretStr

from ecommerce_agent import bootstrap
from ecommerce_agent.agent.models.contracts import ModelProvider
from ecommerce_agent.agent.runtime.context import DEFAULT_SYSTEM_PROMPT
from ecommerce_agent.api.app import create_http_app
from ecommerce_agent.api.commerce_web import validate_web_directory
from ecommerce_agent.api.dependencies import (
    clear_api_dependencies,
    install_api_dependencies,
)
from ecommerce_agent.commerce.aftersales_service import AfterSaleService
from ecommerce_agent.commerce.assets import ImageAssetService
from ecommerce_agent.commerce.payment_reviews import PaymentReviewService
from ecommerce_agent.commerce.payment_service import PaymentService
from ecommerce_agent.commerce.purchasing import PurchasingService
from ecommerce_agent.commerce.refund_reviews import RefundReviewService
from ecommerce_agent.core.settings import AppEnvironment, Settings
from ecommerce_agent.infrastructure.database.aftersales import PostgresAfterSaleRepository
from ecommerce_agent.infrastructure.database.code_trace import TraceJournal
from ecommerce_agent.infrastructure.database.image_assets import PostgresImageAssetRepository
from ecommerce_agent.infrastructure.database.merchant_overview import PostgresMerchantOverview
from ecommerce_agent.infrastructure.database.payment_reviews import PostgresPaymentReviewRepository
from ecommerce_agent.infrastructure.database.payments import PostgresPaymentRepository
from ecommerce_agent.infrastructure.database.readiness import PostgresReadinessProbe
from ecommerce_agent.infrastructure.database.recovery import ensure_recovery_released
from ecommerce_agent.infrastructure.database.refund_reviews import PostgresRefundReviewRepository
from ecommerce_agent.infrastructure.database.run_proposals import PostgresRunProposals
from ecommerce_agent.infrastructure.database.session import (
    build_async_engine,
    build_session_factory,
)
from ecommerce_agent.infrastructure.database.session_store import PostgresSessionStore
from ecommerce_agent.infrastructure.mcp.http import install_task_mcp
from ecommerce_agent.infrastructure.media.configuration import private_image_directory
from ecommerce_agent.infrastructure.media.files import FileBlobStore
from ecommerce_agent.infrastructure.media.raster import PillowUploadNormalizer
from ecommerce_agent.infrastructure.models.openai_responses import (
    DASHSCOPE_BEIJING_ENDPOINT,
    DASHSCOPE_SINGAPORE_ENDPOINT,
    OpenAIResponsesModelProvider,
    OpenAIResponsesOptions,
)
from ecommerce_agent.infrastructure.telemetry import OtelTelemetry
from ecommerce_agent.observability.logging import configure_logging
from ecommerce_agent.portfolio.buy_now import PostgresPortfolioBuyNow
from ecommerce_agent.portfolio.code_atlas import install_code_atlas
from ecommerce_agent.portfolio.fixtures import PORTFOLIO_BUY_ANSWER
from ecommerce_agent.portfolio.identity import PortfolioActorResolver, PortfolioIdentityService
from ecommerce_agent.portfolio.provider import PortfolioDemoProvider
from ecommerce_agent.portfolio.providers import SyntheticPaymentProvider, SyntheticRefundProvider
from ecommerce_agent.portfolio.purchasing import PostgresPortfolioPurchasingRepository
from ecommerce_agent.portfolio.quality import (
    QUALITY_POLICY_VERSION,
    QUALITY_SHOPPING_TOOLS,
    QualityProfileMiddleware,
    evaluation_tool_allowed,
    quality_profile_from_environment,
)
from ecommerce_agent.portfolio.quality_seed import QUALITY_FIXTURE_VERSION
from ecommerce_agent.portfolio.web import install_portfolio_web
from ecommerce_agent.tools.adapters.portfolio_buy_now import PortfolioBuyNowTool

_QUALITY_MODEL_NAME = re.compile(r"qwen[a-z0-9.-]{1,62}\Z")
_BUY_PROMPT = (
    " In the portfolio Demo, a synthetic customer may explicitly ask to buy "
    "one unambiguous product. Re-read current product data by exact ID or "
    "search when the identity is not known, then use "
    "portfolio_buy_now with its product ID and the stated quantity, or 1 "
    "if the customer omitted quantity. This tool "
    "creates a single-item order and schedules synthetic automatic payment. "
    "Never use it for a merchant, a vague request, or a non-Demo identity. "
    "Report only the order and payment state observed from tools; do not "
    "claim payment succeeded until the server confirms it."
    " An explicit request to buy this item may refer to the latest successful "
    "single-product detail view; re-read that exact ID instead of asking the "
    "customer to repeat a name or SKU. A short quantity confirmation may "
    "continue an unfinished purchase, never repeat a completed purchase. "
    "A past recommendation alone is not a purchase instruction."
)
_QUALITY_PROMPT = (
    " In this isolated evaluation, tools may read business data and prepare an "
    "aftersales proposal when authorized. No tool submits, confirms, purchases, "
    "pays, or issues a refund. Report a prepared proposal as pending confirmation."
)
_QUALITY_TERMINAL_ANSWERS = {
    "prepare_aftersales_request": '{"outcome":"unknown","content":"售后提案待确认。","facts":[]}',
}


def _error() -> NoReturn:
    raise bootstrap.BootstrapConfigurationError(
        "Portfolio Demo configuration is invalid."
    ) from None


def create_portfolio_demo_app(*, settings: Settings) -> FastAPI:
    try:
        quality_profile, strategy = quality_profile_from_environment()
    except ValueError:
        _error()
    quality_api_key = os.environ.get("PORTFOLIO_QUALITY_OPENAI_API_KEY", "").strip()
    quality_openai = quality_profile and settings.demo_provider == "openai"
    compact_setting = os.environ.get("PORTFOLIO_QUALITY_COMPACT_SHOPPING_PAYLOAD", "false")
    compact_shopping = compact_setting == "true"
    model_region = os.environ.get("PORTFOLIO_QUALITY_OPENAI_REGION", "singapore").strip().lower()
    model_name = os.environ.get("PORTFOLIO_QUALITY_OPENAI_MODEL", "qwen3.8-flash").strip()
    quality_source = os.environ.get("PORTFOLIO_QUALITY_SOURCE_SHA256", "").strip().lower()
    if (
        settings.environment is not AppEnvironment.DEMO
        or os.environ.get("APP_ENV", "").strip().lower() != "portfolio-demo"
        or (settings.demo_provider == "openai" and not quality_openai)
        or compact_setting not in {"true", "false"}
        or (compact_shopping and not quality_openai)
        or bool(quality_api_key) != quality_openai
        or (
            quality_openai
            and (model_region not in {"singapore", "beijing"}
                 or not _QUALITY_MODEL_NAME.fullmatch(model_name))
        )
        or (quality_profile and settings.agent_mcp_enabled)
        or (
            quality_profile and quality_source
            and not re.fullmatch(r"[0-9a-f]{64}", quality_source)
        )
        or (
            (settings.demo_provider == "deepseek")
            != (settings.portfolio_deepseek_api_key is not None)
        )
        or settings.portfolio_demo_origin is None
        or settings.portfolio_demo_session_key is None
        or settings.database_url is None
        or any(
            value is not None
            for value in (
                settings.openai_api_key,
                settings.openai_model,
                settings.openai_images_api_key,
                settings.openai_images_model,
                settings.telemetry_otlp_endpoint,
                settings.auth_issuer,
                settings.auth_audience,
                settings.auth_jwks_url,
                settings.auth_browser_client_id,
                settings.auth_browser_client_secret,
                settings.auth_browser_origin,
                settings.auth_browser_authorization_url,
                settings.auth_browser_token_url,
                settings.auth_browser_csrf_key,
                settings.wechatpay_mchid,
                settings.wechatpay_appid,
                settings.wechatpay_merchant_serial,
                settings.wechatpay_private_key_pem,
                settings.wechatpay_api_v3_key,
                settings.wechatpay_public_key_id,
                settings.wechatpay_public_key_pem,
                settings.wechatpay_notify_url,
                settings.wechatpay_refund_notify_url,
                settings.wechatpay_bill_tenant_id,
            )
        )
    ):
        _error()
    key_text = settings.portfolio_demo_session_key.get_secret_value()
    key = None
    with suppress(ValueError):
        candidate = bytes.fromhex(key_text)
        if len(candidate) == 32:
            key = candidate
    if key is None:
        _error()
    directory = Path(settings.demo_static_dir or "frontend/dist")
    static_directory = None
    with suppress(OSError, ValueError):
        static_directory = validate_web_directory(str(directory))
    if static_directory is None:
        _error()
    image_directory = None
    if settings.image_storage_dir is not None:
        with suppress(OSError, ValueError):
            image_directory = private_image_directory(
                settings.image_storage_dir, (str(static_directory),)
            )
        if image_directory is None:
            _error()
    identity = PortfolioIdentityService(
        origin=settings.portfolio_demo_origin,
        key=key,
    )
    database_options = bootstrap._database_options(settings)
    runtime_options = bootstrap._runtime_options(settings)
    if quality_profile:
        try:
            reservation = int(os.environ.get(
                "PORTFOLIO_QUALITY_MAX_RESERVED_TOKENS", str(runtime_options.max_reserved_tokens),
            ))
            runtime_options = replace(runtime_options, max_reserved_tokens=reservation)
        except ValueError:
            _error()
        if strategy != "A":
            runtime_options = replace(runtime_options, quality_strategy=strategy)
    tool_options = bootstrap._tool_options(settings)
    provider_options = None
    provider_name: Literal["deterministic", "deepseek", "openai"] = "deterministic"
    if settings.portfolio_deepseek_api_key is not None:
        provider_name = "deepseek"
        provider_options = OpenAIResponsesOptions(
            api_key=settings.portfolio_deepseek_api_key,
            endpoint="https://api.deepseek.com/responses",
            model="deepseek-flash",
            max_output_tokens=settings.openai_max_output_tokens,
            max_input_bytes=settings.agent_max_input_bytes,
            max_response_bytes=settings.openai_max_response_bytes,
        )
    elif quality_openai:
        provider_name = "openai"
        provider_options = OpenAIResponsesOptions(
            api_key=SecretStr(quality_api_key),
            endpoint=(
                DASHSCOPE_BEIJING_ENDPOINT
                if model_region == "beijing"
                else DASHSCOPE_SINGAPORE_ENDPOINT
            ),
            model=model_name,
            max_output_tokens=settings.openai_max_output_tokens,
            max_input_bytes=settings.agent_max_input_bytes,
            max_response_bytes=settings.openai_max_response_bytes,
            compact_shopping_payload=compact_shopping,
        )
    configure_logging(settings.log_level, production_safe=True)

    @asynccontextmanager
    async def lifespan(app: FastAPI):  # type: ignore[no-untyped-def]
        failed = False
        try:
            async with AsyncExitStack() as stack:
                engine = build_async_engine(database_options)
                stack.push_async_callback(bootstrap._run_owned_cleanup, engine.dispose)
                await ensure_recovery_released(engine)
                readiness = PostgresReadinessProbe(
                    engine=engine,
                    timeout_seconds=settings.database_readiness_timeout_seconds,
                )
                stack.push_async_callback(bootstrap._run_owned_cleanup, readiness.aclose)
                factory = build_session_factory(engine)
                from ecommerce_agent.infrastructure.database.browser_identity import (
                    PostgresBrowserIdentityStore,
                )

                identity.use_store(PostgresBrowserIdentityStore(
                    factory, identity_capacity_policy="evict_oldest",
                ))
                store = PostgresSessionStore(
                    factory,
                    run_timeout_seconds=settings.agent_run_timeout_seconds,
                    transaction_timeout_seconds=settings.session_database_timeout_seconds,
                    limits=bootstrap._resource_limits(settings, demo=True),
                )
                telemetry = OtelTelemetry(exporter=None, batch_export=False)
                stack.push_async_callback(bootstrap._run_owned_cleanup, telemetry.aclose)
                model_provider: ModelProvider = PortfolioDemoProvider()
                if provider_options is not None:
                    model_client = bootstrap._build_openai_http_client()
                    stack.push_async_callback(bootstrap._run_owned_cleanup, model_client.aclose)
                    model_provider = OpenAIResponsesModelProvider(
                        client=model_client, options=provider_options
                    )
                buyer = None if quality_profile else PostgresPortfolioBuyNow(factory)
                dependencies = bootstrap._compose_api_dependencies(
                    engine=engine,
                    model_provider=model_provider,
                    actor_resolver=PortfolioActorResolver(identity),
                    runtime_options=runtime_options,
                    task_tool_filter=settings.agent_task_tool_filter,
                    tool_options=tool_options,
                    readiness_probe=readiness,
                    store=store,
                    telemetry=telemetry,
                    enable_catalog_proposals=True,
                    enable_synthetic_dispatch_batch=not quality_profile,
                    image_proposal_model=None,
                    extra_tools=(PortfolioBuyNowTool(buyer),) if buyer is not None else (),
                    terminal_tool_answers=(
                        _QUALITY_TERMINAL_ANSWERS if quality_profile
                        else {"portfolio_buy_now": PORTFOLIO_BUY_ANSWER}
                    ),
                    system_prompt=DEFAULT_SYSTEM_PROMPT + (
                        _QUALITY_PROMPT if quality_profile else _BUY_PROMPT
                    ),
                    registry_tool_filter=evaluation_tool_allowed if quality_profile else None,
                    tool_policy_version=QUALITY_POLICY_VERSION if quality_profile else None,
                )
                payment_provider = SyntheticPaymentProvider()
                journal = TraceJournal(factory)
                if dependencies.persistent_chat_service is not None:
                    dependencies.persistent_chat_service.enable_code_trace(journal)
                app.state.code_atlas_journal = journal
                stack.callback(lambda: setattr(app.state, "code_atlas_journal", None))
                refund_provider = SyntheticRefundProvider(factory)
                if dependencies.agent_aftersales is not None:
                    dependencies.agent_aftersales.configure_provider(refund_provider.key)
                if dependencies.managed_refund_lookup is not None:
                    dependencies.managed_refund_lookup.configure_provider(refund_provider.key)
                dependencies = replace(
                    dependencies,
                    browser_identity_service=identity,
                    image_asset_service=(
                        ImageAssetService(
                            PostgresImageAssetRepository(factory),
                            FileBlobStore(image_directory, read_concurrency=12),
                            PillowUploadNormalizer(),
                        )
                        if image_directory is not None
                        else None
                    ),
                    portfolio_purchase_recovery=buyer,
                    purchasing_service=PurchasingService(
                        PostgresPortfolioPurchasingRepository(factory)
                    ),
                    payment_service=PaymentService(
                        PostgresPaymentRepository(factory), payment_provider
                    ),
                    payment_review_service=PaymentReviewService(
                        PostgresPaymentReviewRepository(factory), payment_provider
                    ),
                    aftersales_service=AfterSaleService(
                        PostgresAfterSaleRepository(factory), refund_provider
                    ),
                    refund_review_service=RefundReviewService(
                        PostgresRefundReviewRepository(factory), refund_provider
                    ),
                    merchant_overview=PostgresMerchantOverview(factory),
                    run_proposals=PostgresRunProposals(factory),
                )
                if not await readiness.check():
                    _error()
                await store.interrupt_expired_runs(limit=1_000)
                stack.callback(clear_api_dependencies, app)
                install_api_dependencies(app, dependencies)
                if not quality_profile and settings.runtime_role in {"all", "business-worker"}:
                    if dependencies.purchasing_service is not None:
                        await stack.enter_async_context(
                            dependencies.purchasing_service.worker(telemetry=telemetry)
                        )
                    if dependencies.payment_service is not None:
                        await stack.enter_async_context(
                            dependencies.payment_service.worker(telemetry=telemetry)
                        )
                    if dependencies.aftersales_service is not None:
                        await stack.enter_async_context(
                            dependencies.aftersales_service.worker(telemetry=telemetry)
                        )
                    if dependencies.refund_review_service is not None:
                        await stack.enter_async_context(
                            dependencies.refund_review_service.worker(telemetry=telemetry)
                        )
                if (
                    settings.runtime_role in {"all", "agent-worker"}
                    and dependencies.persistent_chat_service is not None
                ):
                    await stack.enter_async_context(dependencies.persistent_chat_service.workers())
                logging.getLogger("ecommerce_agent").info(
                    "portfolio_demo_started",
                    extra={"external_providers": provider_name},
                )
                yield
        except asyncio.CancelledError:
            raise
        except Exception:
            failed = True
        if failed:
            _error()

    app = create_http_app(
        app_name="E-commerce Agent Portfolio Demo",
        lifespan=lifespan,
        production_safe=True,
    )
    if settings.agent_mcp_enabled:
        install_task_mcp(app)
    install_code_atlas(app, identity)
    if quality_profile:
        app.add_middleware(QualityProfileMiddleware)
    quality_metadata: dict[str, object] | None = None
    if quality_profile:
        quality_metadata = {
            "quality_profile": True,
            "quality_strategy": strategy,
            "quality_compact_shopping_payload": compact_shopping,
            "quality_policy_version": QUALITY_POLICY_VERSION,
            "quality_fixture_version": QUALITY_FIXTURE_VERSION,
            "quality_shopping_tools": sorted(QUALITY_SHOPPING_TOOLS),
            "quality_limits": {
                "max_reserved_tokens": runtime_options.max_reserved_tokens,
                "max_steps": runtime_options.max_steps,
                "max_tool_calls": runtime_options.max_tool_calls,
                "run_timeout_seconds": runtime_options.run_timeout_seconds,
                "model_timeout_seconds": runtime_options.model_timeout_seconds,
                "max_output_tokens": runtime_options.model_output_reserve,
            },
        }
        if quality_openai:
            quality_metadata.update(quality_model_region=model_region, quality_reasoning="disabled")
        if quality_source:
            quality_metadata["quality_source_sha256"] = quality_source
    install_portfolio_web(
        app,
        directory=static_directory,
        identity=identity,
        model_provider=provider_name,
        model_name=provider_options.model if provider_options is not None else None,
        quality_metadata=quality_metadata,
    )
    return app
