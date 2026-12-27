from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from starlette.types import Lifespan

from ecommerce_agent.api.error_mapping import (
    request_validation_exception_handler,
)
from ecommerce_agent.api.identity import identity_exception_handler
from ecommerce_agent.api.middleware.catalog_body_limit import CatalogBodyLimitMiddleware
from ecommerce_agent.api.middleware.request_context import TraceContextMiddleware
from ecommerce_agent.api.middleware.unexpected_error import (
    UnexpectedErrorSanitizingMiddleware,
)
from ecommerce_agent.api.routes.address_book import router as address_book_router
from ecommerce_agent.api.routes.aftersales import router as aftersales_router
from ecommerce_agent.api.routes.agent_chat import router as agent_chat_router
from ecommerce_agent.api.routes.agent_tasks import router as agent_tasks_router
from ecommerce_agent.api.routes.agent_workflows import router as agent_workflows_router
from ecommerce_agent.api.routes.cart_proposals import router as cart_proposals_router
from ecommerce_agent.api.routes.catalog_proposals import router as catalog_proposals_router
from ecommerce_agent.api.routes.commerce import router as commerce_router
from ecommerce_agent.api.routes.dispatch_proposals import router as dispatch_proposals_router
from ecommerce_agent.api.routes.execution_steps import router as execution_steps_router
from ecommerce_agent.api.routes.fulfillment import router as fulfillment_router
from ecommerce_agent.api.routes.health import router as health_router
from ecommerce_agent.api.routes.identity import router as identity_router
from ecommerce_agent.api.routes.image_assets import asset_error_handler
from ecommerce_agent.api.routes.image_assets import router as image_assets_router
from ecommerce_agent.api.routes.image_assets import storefront_router as product_images_router
from ecommerce_agent.api.routes.image_jobs import router as image_jobs_router
from ecommerce_agent.api.routes.image_proposals import router as image_proposals_router
from ecommerce_agent.api.routes.merchant_overview import router as merchant_overview_router
from ecommerce_agent.api.routes.metrics import router as metrics_router
from ecommerce_agent.api.routes.payment_reviews import router as payment_reviews_router
from ecommerce_agent.api.routes.payments import router as payments_router
from ecommerce_agent.api.routes.purchasing import router as purchasing_router
from ecommerce_agent.api.routes.reconciliation_reviews import (
    router as reconciliation_reviews_router,
)
from ecommerce_agent.api.routes.reconciliations import router as reconciliations_router
from ecommerce_agent.api.routes.refund_notifications import router as refund_notifications_router
from ecommerce_agent.api.routes.refund_reviews import router as refund_reviews_router
from ecommerce_agent.api.routes.run_proposals import router as run_proposals_router
from ecommerce_agent.api.routes.sessions import router as sessions_router
from ecommerce_agent.api.routes.storefront import router as storefront_router
from ecommerce_agent.identity.contracts import IdentityError
from ecommerce_agent.media.assets import AssetError


def create_http_app(
    *,
    app_name: str,
    lifespan: Lifespan[FastAPI] | None = None,
    production_safe: bool = False,
) -> FastAPI:
    app = FastAPI(title=app_name, lifespan=lifespan)
    app.add_middleware(CatalogBodyLimitMiddleware)
    app.add_middleware(UnexpectedErrorSanitizingMiddleware)
    app.add_middleware(TraceContextMiddleware, production_safe=production_safe)
    app.add_exception_handler(
        RequestValidationError,
        request_validation_exception_handler,
    )
    app.add_exception_handler(IdentityError, identity_exception_handler)
    app.add_exception_handler(AssetError, asset_error_handler)
    app.include_router(agent_chat_router)
    app.include_router(agent_tasks_router)
    app.include_router(agent_workflows_router)
    app.include_router(health_router)
    app.include_router(sessions_router)
    app.include_router(metrics_router)
    app.include_router(commerce_router)
    app.include_router(identity_router)
    app.include_router(storefront_router)
    app.include_router(image_assets_router)
    app.include_router(product_images_router)
    app.include_router(image_jobs_router)
    app.include_router(catalog_proposals_router)
    app.include_router(image_proposals_router)
    app.include_router(purchasing_router)
    app.include_router(address_book_router)
    app.include_router(payments_router)
    app.include_router(aftersales_router)
    app.include_router(refund_notifications_router)
    app.include_router(fulfillment_router)
    app.include_router(dispatch_proposals_router)
    app.include_router(cart_proposals_router)
    app.include_router(payment_reviews_router)
    app.include_router(merchant_overview_router)
    app.include_router(run_proposals_router)
    app.include_router(execution_steps_router)
    app.include_router(refund_reviews_router)
    app.include_router(reconciliations_router)
    app.include_router(reconciliation_reviews_router)
    return app
