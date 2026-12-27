from pathlib import Path

import pytest
from pydantic import SecretStr

from ecommerce_agent.bootstrap import BootstrapConfigurationError, create_production_app
from tests.test_production_bootstrap import production_settings


def test_image_model_requires_private_storage_and_never_exposes_key(tmp_path: Path) -> None:
    with pytest.raises(BootstrapConfigurationError) as caught:
        create_production_app(
            settings=production_settings(
                openai_images_model="image-test",
                openai_images_api_key=SecretStr("PRIVATE_IMAGE_KEY"),
            )
        )
    assert "PRIVATE_IMAGE_KEY" not in str(caught.value)
    with pytest.raises(BootstrapConfigurationError):
        create_production_app(
            settings=production_settings(
                image_storage_dir=str(tmp_path),
                openai_images_api_key=SecretStr("PRIVATE_IMAGE_KEY"),
            )
        )
    app = create_production_app(
        settings=production_settings(
            image_storage_dir=str(tmp_path), openai_images_model="image-test"
        )
    )
    assert app is not None
