from uuid import UUID

from ecommerce_agent.security.actor import ActorContext


def test_actor_context_keeps_an_optional_verified_subject() -> None:
    actor = ActorContext(
        tenant_id=UUID("00000000-0000-0000-0000-000000000001"),
        customer_id=UUID("00000000-0000-0000-0000-000000000101"),
        subject="oidc-user-42",
    )

    assert actor.subject == "oidc-user-42"
