from pathlib import Path

import pytest

from ecommerce_agent.infrastructure.media.configuration import private_image_directory


def test_private_directory_cannot_overlap_static_tree(tmp_path: Path) -> None:
    public = tmp_path / "public"
    public.mkdir()
    private = tmp_path / "private"
    private.mkdir()
    assert private_image_directory(str(private), (str(public),)) == private.resolve()
    for value in (public, tmp_path, public / "images"):
        value.mkdir(exist_ok=True)
        with pytest.raises(ValueError, match="Invalid private image directory"):
            private_image_directory(str(value), (str(public),))
    with pytest.raises(ValueError):
        private_image_directory(str(tmp_path / "missing"), ())
