import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ecommerce_agent.identity.contracts import IdentityError
from ecommerce_agent.infrastructure.database.browser_identity import PostgresBrowserIdentityStore
from ecommerce_agent.portfolio.fixtures import PORTFOLIO_CUSTOMER
from ecommerce_agent.portfolio.identity import PortfolioIdentityService
from ecommerce_agent.portfolio.seed import ensure_base_anchors
from tests.integration.modules.catalog.test_catalog_management import factory

__all__ = ["factory"]
pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def test_synthetic_browser_session_survives_api_replacement_and_revokes_everywhere(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    await ensure_base_anchors(factory)
    first = PortfolioIdentityService(
        origin="http://127.0.0.1:18202", key=b"k" * 32, store=PostgresBrowserIdentityStore(factory)
    )
    second = PortfolioIdentityService(
        origin="http://127.0.0.1:18202", key=b"k" * 32, store=PostgresBrowserIdentityStore(factory)
    )
    handle = await first.issue_session("customer")
    current = await second.get_session(handle)
    assert current.session.actor == PORTFOLIO_CUSTOMER
    await first.logout(handle, current.csrf_token)
    with pytest.raises(IdentityError, match="Browser identity"):
        await second.get_session(handle)
