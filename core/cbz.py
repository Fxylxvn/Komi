"""Lossless CBZ generation and validation."""

from __future__ import annotations

import zipfile
from collections.abc import Callable
from pathlib import Path

from .archive import ArchiveValidationError, add_file
from .scanner import Volume


def image_entry_names(volume: Volume) -> tuple[str, ...]:
    """Return predictable, zero-padded image names in page order."""
    total = len(volume.images)
    width = max(4, len(str(total)))
    return tuple(
        f"{index:0{width}d}.{image.extension}"
        for index, image in enumerate(volume.images, start=1)
    )


def build_cbz(
    destination: Path,
    volume: Volume,
    progress: Callable[[int, int], None] | None = None,
) -> None:
    """Write the original image bytes into a ZIP-compatible CBZ archive."""
    if not volume.images:
        raise ValueError("Cannot build a CBZ from a volume with no images.")
    total = len(volume.images)
    names = image_entry_names(volume)
    with zipfile.ZipFile(destination, "w", allowZip64=True) as archive:
        for current, (image, name) in enumerate(zip(volume.images, names), start=1):
            add_file(archive, name, image.source, zipfile.ZIP_STORED)
            if progress is not None:
                progress(current, total)


def validate_cbz(path: Path, volume: Volume) -> None:
    """Check the entry list, methods, CRCs, and original image sizes."""
    expected_names = list(image_entry_names(volume))
    expected_sizes = {
        name: image.byte_size for name, image in zip(expected_names, volume.images)
    }
    try:
        with zipfile.ZipFile(path) as archive:
            infos = archive.infolist()
            names = [info.filename for info in infos]
            if names != expected_names:
                raise ArchiveValidationError(
                    "CBZ entries do not match the expected zero-padded image list "
                    f"for {len(expected_names)} pages."
                )
            for info in infos:
                if info.is_dir():
                    raise ArchiveValidationError(
                        f"CBZ contains an unexpected directory entry: '{info.filename}'."
                    )
                if info.compress_type != zipfile.ZIP_STORED:
                    raise ArchiveValidationError(
                        f"CBZ image '{info.filename}' is not stored without compression."
                    )
                expected_size = expected_sizes[info.filename]
                if info.file_size != expected_size:
                    raise ArchiveValidationError(
                        f"CBZ image '{info.filename}' has {info.file_size} bytes; "
                        f"the inspected source image had {expected_size} bytes."
                    )
            bad_entry = archive.testzip()
            if bad_entry is not None:
                raise ArchiveValidationError(
                    f"CBZ entry '{bad_entry}' failed its CRC check."
                )
    except ArchiveValidationError:
        raise
    except (OSError, zipfile.BadZipFile) as exc:
        raise ArchiveValidationError(f"Invalid CBZ archive '{path}': {exc}") from exc
