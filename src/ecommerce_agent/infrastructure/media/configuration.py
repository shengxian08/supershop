"""Private storage must exist and remain outside every configured static tree."""

from pathlib import Path


def private_image_directory(value: str, static_directories: tuple[str, ...]) -> Path:
    try:
        requested = Path(value)
        root = requested.resolve(strict=True)
        if not root.is_dir() or requested.is_symlink():
            raise ValueError
        for directory in static_directories:
            public = Path(directory).resolve()
            if root.is_relative_to(public) or public.is_relative_to(root):
                raise ValueError
        return root
    except (ValueError, OSError):
        pass
    raise ValueError("Invalid private image directory.")
