from dataclasses import dataclass
from typing import Protocol
from uuid import UUID

from fastapi import FastAPI, Request

from ecommerce_agent.agent.application.persistent import PersistentAgentChatService
from ecommerce_agent.agent.application.service import AgentChatService
from ecommerce_agent.agent.application.task_gateway import TaskToolGateway
from ecommerce_agent.commerce.address_book import AddressBookRepository
from ecommerce_agent.commerce.aftersales_service import AfterSaleService
from ecommerce_agent.commerce.agent_aftersales import AfterSaleAgentService, PolicyAgentService
from ecommerce_agent.commerce.agent_workflows import WorkflowService
from ecommerce_agent.commerce.application import CatalogManagementService
from ecommerce_agent.commerce.assets import ImageAssetService
from ecommerce_agent.commerce.cart_proposals import CartProposalService
from ecommerce_agent.commerce.dispatch_proposals import DispatchProposalService
from ecommerce_agent.commerce.fulfillment import FulfillmentService
from ecommerce_agent.commerce.image_jobs import ImageJobService
from ecommerce_agent.commerce.image_proposals import ImageProposalService
from ecommerce_agent.commerce.merchant_overview import MerchantOverviewReader
from ecommerce_agent.commerce.payment_reviews import PaymentReviewService
from ecommerce_agent.commerce.payment_service import PaymentService
from ecommerce_agent.commerce.proposals import CatalogProposalService
from ecommerce_agent.commerce.purchasing import PurchasingService
from ecommerce_agent.commerce.reconciliation_reviews import ReconciliationReviewRepository
from ecommerce_agent.commerce.reconciliations import ReconciliationService
from ecommerce_agent.commerce.refund_notification_service import RefundNotificationService
from ecommerce_agent.commerce.refund_reviews import ManagedRefundLookupService, RefundReviewService
from ecommerce_agent.commerce.run_proposals import RunProposalReader
from ecommerce_agent.commerce.storefront import StorefrontService
from ecommerce_agent.core.readiness import ReadinessProbe
from ecommerce_agent.execution.ports import StepStore
from ecommerce_agent.identity.service import BrowserIdentityService
from ecommerce_agent.observability.telemetry import Telemetry
from ecommerce_agent.security.actor import ActorContext
from ecommerce_agent.security.authentication import AuthenticationError, TokenVerifier

_DEFAULT_MAX_BEARER_TOKEN_BYTES = 16 * 1024


class ActorResolver(Protocol):
    async def resolve(self, request: Request) -> ActorContext: ...


class PortfolioPurchaseRecovery(Protocol):
    async def recover(self, actor: ActorContext, run_id: UUID) -> UUID | None: ...


@dataclass(frozen=True, slots=True)
class StaticActorResolver:
    actor: ActorContext

    async def resolve(self, request: Request) -> ActorContext:
        del request
        return self.actor


@dataclass(frozen=True, slots=True)
class BearerActorResolver:
    """Extract a strictly formatted bearer token for a provider-neutral verifier."""

    verifier: TokenVerifier
    max_token_bytes: int = _DEFAULT_MAX_BEARER_TOKEN_BYTES

    def __post_init__(self) -> None:
        if isinstance(self.max_token_bytes, bool) or self.max_token_bytes <= 0:
            raise ValueError("max_token_bytes must be positive")

    async def resolve(self, request: Request) -> ActorContext:
        values = request.headers.getlist("authorization")
        if len(values) != 1:
            raise AuthenticationError()
        value = values[0]
        prefix = "Bearer "
        if not value.startswith(prefix):
            raise AuthenticationError()
        token = value.removeprefix(prefix)
        if (
            not token
            or not token.isascii()
            or any(character.isspace() for character in token)
            or len(token.encode("ascii")) > self.max_token_bytes
        ):
            raise AuthenticationError()
        return await self.verifier.verify(token)


@dataclass(frozen=True, slots=True)
class ApiDependencies:
    agent_chat_service: AgentChatService
    actor_resolver: ActorResolver
    readiness_probe: ReadinessProbe
    persistent_chat_service: PersistentAgentChatService | None = None
    telemetry: Telemetry | None = None
    catalog_management_service: CatalogManagementService | None = None
    browser_identity_service: BrowserIdentityService | None = None
    storefront_service: StorefrontService | None = None
    image_asset_service: ImageAssetService | None = None
    image_job_service: ImageJobService | None = None
    image_proposal_service: ImageProposalService | None = None
    catalog_proposal_service: CatalogProposalService | None = None
    purchasing_service: PurchasingService | None = None
    address_book: AddressBookRepository | None = None
    payment_service: PaymentService | None = None
    fulfillment_service: FulfillmentService | None = None
    dispatch_proposal_service: DispatchProposalService | None = None
    cart_proposal_service: CartProposalService | None = None
    payment_review_service: PaymentReviewService | None = None
    refund_review_service: RefundReviewService | None = None
    reconciliation_service: ReconciliationService | None = None
    reconciliation_reviews: ReconciliationReviewRepository | None = None
    merchant_overview: MerchantOverviewReader | None = None
    run_proposals: RunProposalReader | None = None
    execution_steps: StepStore | None = None
    aftersales_service: AfterSaleService | None = None
    refund_notification_service: RefundNotificationService | None = None
    portfolio_purchase_recovery: PortfolioPurchaseRecovery | None = None
    agent_aftersales: AfterSaleAgentService | None = None
    agent_policies: PolicyAgentService | None = None
    task_executor: TaskToolGateway | None = None
    workflow_service: WorkflowService | None = None
    managed_refund_lookup: ManagedRefundLookupService | None = None


_STATE_KEY = "ecommerce_agent_api_dependencies"


def install_api_dependencies(app: FastAPI, dependencies: ApiDependencies) -> None:
    setattr(app.state, _STATE_KEY, dependencies)


def clear_api_dependencies(app: FastAPI) -> None:
    if hasattr(app.state, _STATE_KEY):
        delattr(app.state, _STATE_KEY)


def _dependencies(request: Request) -> ApiDependencies:
    value = getattr(request.app.state, _STATE_KEY, None)
    if not isinstance(value, ApiDependencies):
        raise RuntimeError("API dependencies are not initialized")
    return value


def get_agent_chat_service(request: Request) -> AgentChatService:
    return _dependencies(request).agent_chat_service


def get_actor_resolver(request: Request) -> ActorResolver:
    return _dependencies(request).actor_resolver


def get_image_job_service(request: Request) -> ImageJobService | None:
    return _dependencies(request).image_job_service


def get_purchasing_service(request: Request) -> PurchasingService | None:
    return _dependencies(request).purchasing_service


def get_address_book(request: Request) -> AddressBookRepository | None:
    return _dependencies(request).address_book


def get_payment_service(request: Request) -> PaymentService | None:
    return _dependencies(request).payment_service


def get_fulfillment_service(request: Request) -> FulfillmentService | None:
    return _dependencies(request).fulfillment_service


def get_cart_proposal_service(request: Request) -> CartProposalService | None:
    return _dependencies(request).cart_proposal_service


def get_dispatch_proposal_service(request: Request) -> DispatchProposalService | None:
    return _dependencies(request).dispatch_proposal_service


def get_payment_review_service(request: Request) -> PaymentReviewService | None:
    return _dependencies(request).payment_review_service


def get_image_proposal_service(request: Request) -> ImageProposalService | None:
    return _dependencies(request).image_proposal_service


def get_catalog_proposal_service(request: Request) -> CatalogProposalService | None:
    return _dependencies(request).catalog_proposal_service


def get_readiness_probe(request: Request) -> ReadinessProbe:
    return _dependencies(request).readiness_probe


def get_persistent_chat_service(request: Request) -> PersistentAgentChatService | None:
    return _dependencies(request).persistent_chat_service


def get_portfolio_purchase_recovery(request: Request) -> PortfolioPurchaseRecovery | None:
    return _dependencies(request).portfolio_purchase_recovery


def telemetry_for_app(app: object) -> Telemetry | None:
    value = getattr(getattr(app, "state", None), _STATE_KEY, None)
    return value.telemetry if isinstance(value, ApiDependencies) else None


def get_telemetry(request: Request) -> Telemetry | None:
    return _dependencies(request).telemetry


def get_catalog_management_service(request: Request) -> CatalogManagementService | None:
    return _dependencies(request).catalog_management_service


def get_browser_identity_service(request: Request) -> BrowserIdentityService | None:
    return _dependencies(request).browser_identity_service


def get_storefront_service(request: Request) -> StorefrontService | None:
    return _dependencies(request).storefront_service


def get_image_asset_service(request: Request) -> ImageAssetService | None:
    return _dependencies(request).image_asset_service


def get_aftersales_service(request: Request) -> AfterSaleService | None:
    return _dependencies(request).aftersales_service


def get_refund_notification_service(request: Request) -> RefundNotificationService | None:
    return _dependencies(request).refund_notification_service


def get_refund_review_service(request: Request) -> RefundReviewService | None:
    return _dependencies(request).refund_review_service


def get_reconciliation_service(request: Request) -> ReconciliationService | None:
    return _dependencies(request).reconciliation_service


def get_reconciliation_reviews(request: Request) -> ReconciliationReviewRepository | None:
    return _dependencies(request).reconciliation_reviews


def get_merchant_overview(request: Request) -> MerchantOverviewReader | None:
    return _dependencies(request).merchant_overview


def get_run_proposals(request: Request) -> RunProposalReader | None:
    return _dependencies(request).run_proposals


def get_execution_steps(request: Request) -> StepStore | None:
    return _dependencies(request).execution_steps


def get_agent_aftersales(request: Request) -> AfterSaleAgentService | None:
    return _dependencies(request).agent_aftersales


def get_agent_policies(request: Request) -> PolicyAgentService | None:
    return _dependencies(request).agent_policies


def get_workflow_service(request: Request) -> WorkflowService | None:
    return _dependencies(request).workflow_service
