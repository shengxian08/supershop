import pytest

from ecommerce_agent.core.settings import Settings


@pytest.mark.parametrize("role", ("all", "api", "agent-worker", "business-worker"))
def test_runtime_role_is_explicit_and_backward_compatible(role: str) -> None:
    assert Settings.model_validate({"runtime_role": role}).runtime_role == role
    assert Settings.model_validate({}).runtime_role == "all"
