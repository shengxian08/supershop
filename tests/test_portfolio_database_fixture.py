"""An explicit existing test database must not require a Docker fixture."""

import inspect
from collections.abc import Callable, Iterator
from typing import cast

import pytest
from alembic import command

from tests.integration.portfolio import test_buy_now as portfolio_tests


def test_explicit_database_override_does_not_start_testcontainers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    url = "postgresql+asyncpg://fixture:fixture@localhost:5432/existing_fixture"
    monkeypatch.setenv("ECOMMERCE_PORTFOLIO_TEST_DATABASE_URL", url)
    migrations: list[tuple[str, str]] = []
    monkeypatch.setattr(
        command,
        "upgrade",
        lambda config, revision: migrations.append(
            (config.get_main_option("sqlalchemy.url"), revision)
        ),
    )

    def forbidden_container(*args: object, **kwargs: object) -> None:
        raise AssertionError("An explicit database must not start a container")

    monkeypatch.setattr("testcontainers.community.postgres.PostgresContainer", forbidden_container)
    if hasattr(portfolio_tests, "PostgresContainer"):
        monkeypatch.setattr(portfolio_tests, "PostgresContainer", forbidden_container)
    fixture = cast(Callable[[], Iterator[str]], inspect.unwrap(
        portfolio_tests.portfolio_database_url,
    ))
    selected = fixture()
    assert next(selected) == url
    with pytest.raises(StopIteration):
        next(selected)
    assert migrations == [(url, "head")]
