from importlib.util import find_spec


def test_authentication_port_module_exists() -> None:
    assert find_spec("ecommerce_agent.security.authentication") is not None
