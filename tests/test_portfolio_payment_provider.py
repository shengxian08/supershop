from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from ecommerce_agent.commerce.payments import PaymentCommand
from ecommerce_agent.portfolio.providers import SyntheticPaymentProvider


@pytest.mark.asyncio
async def test_synthetic_payment_moves_to_processing_without_a_fake_native_qr() -> None:
    command = PaymentCommand(
        uuid4(), 29900, "CNY", "合成商品", datetime.now(UTC) + timedelta(minutes=15)
    )
    provider = SyntheticPaymentProvider()

    created = await provider.create(command)
    assert created.state == "processing"
    assert created.code_url is None
    assert created.trade_no == command.trade_no

    settled = await provider.query(command)
    assert settled.state == "paid"
    assert settled.trade_no == created.trade_no
    assert settled.amount_minor == created.amount_minor
