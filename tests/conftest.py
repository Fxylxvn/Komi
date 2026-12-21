"""Shared synthetic-image fixtures for Komi's test suite."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID

import pytest
from PIL import Image, ImageDraw

from core.metadata import BookMetadata, create_book_metadata
from core.scanner import Volume, scan_volume


def _make_image(
    path: Path,
    *,
    size: tuple[int, int] = (120, 180),
    image_format: str | None = None,
    mode: str = "RGB",
    exif: bool = False,
    quality: int = 88,
) -> Path:
    """Create a deterministic synthetic page without external image assets."""
    path.parent.mkdir(parents=True, exist_ok=True)
    image_format = image_format or ("PNG" if path.suffix.lower() == ".png" else "JPEG")
    if mode == "RGBA":
        color: int | tuple[int, ...] = (228, 218, 205, 150)
        ink: int | tuple[int, ...] = (35, 30, 25, 255)
    elif mode == "L":
        color = 220
        ink = 35
    else:
        color = (228, 218, 205)
        ink = (35, 30, 25)

    image = Image.new(mode, size, color)
    draw = ImageDraw.Draw(image)
    stroke = max(1, min(size) // 35)
    draw.rectangle(
        (size[0] // 6, size[1] // 6, size[0] * 5 // 6, size[1] * 5 // 6),
        outline=ink,
        width=stroke,
    )
    draw.line((0, 0, size[0] - 1, size[1] - 1), fill=ink, width=stroke)
    draw.ellipse(
        (size[0] // 3, size[1] // 3, size[0] * 2 // 3, size[1] * 2 // 3),
        fill=ink,
    )

    if image_format == "JPEG":
        save_options: dict[str, object] = {"quality": quality}
        if exif:
            exif_data = Image.Exif()
            exif_data[0x010F] = "Komi synthetic test camera"
            exif_data[0x0110] = "Synthetic test image"
            save_options["exif"] = exif_data
        image.save(path, format="JPEG", **save_options)
    else:
        image.save(path, format=image_format, compress_level=6)
    return path


@pytest.fixture
def make_image() -> Callable[..., Path]:
    return _make_image


@pytest.fixture
def sample_volume(tmp_path: Path, make_image: Callable[..., Path]) -> Path:
    """A four-page mixed-format volume with non-sequential filename lengths."""
    directory = tmp_path / "manga" / "Tom 01"
    make_image(directory / "1.jpg", size=(120, 180), exif=True)
    make_image(directory / "2.PNG", size=(180, 120), mode="RGBA")
    make_image(directory / "10.JPEG", size=(100, 150), quality=92)
    make_image(directory / "3.jpg", size=(140, 210))
    return directory


@pytest.fixture
def scanned_sample(sample_volume: Path) -> Volume:
    return scan_volume(sample_volume)


@pytest.fixture
def sample_metadata() -> BookMetadata:
    return create_book_metadata(
        series="Berserk",
        author="Kentaro Miura",
        language="pl",
        volume=1,
        book_id=UUID("12345678-1234-5678-1234-567812345678"),
        modified=datetime(2026, 12, 21, 19, 0, tzinfo=timezone.utc),
    )


@pytest.fixture
def make_volume(tmp_path: Path, make_image: Callable[..., Path]) -> Callable[..., Path]:
    """Build a small mixed PNG/JPEG volume under a selected collection root."""

    def build(
        name: str,
        *,
        root: Path | None = None,
        pages: int = 3,
        start: int = 1,
    ) -> Path:
        directory = (root if root is not None else tmp_path / "collection") / name
        for index in range(start, start + pages):
            if index % 2:
                make_image(
                    directory / f"{index}.jpg",
                    size=(120 + index, 180 + index),
                    exif=(index == start),
                )
            else:
                make_image(
                    directory / f"{index}.png",
                    size=(180 + index, 120 + index),
                    mode="RGBA",
                )
        return directory

    return build
