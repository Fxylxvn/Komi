"""Discover volume directories and inspect source images without changing them."""

from __future__ import annotations

import os
import re
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from PIL import Image

from .errors import KomiError

SUPPORTED_SUFFIXES = frozenset({".jpg", ".jpeg", ".png"})

# Maps Pillow's detected format to the internal extension and EPUB media type.
IMAGE_FORMATS = {
    "JPEG": ("jpg", "image/jpeg"),
    "PNG": ("png", "image/png"),
}

_DIGITS = re.compile(r"([0-9]+)")
_NATURAL_TOKEN = tuple[int, int | str]
NaturalSortKey = tuple[tuple[_NATURAL_TOKEN, ...], str]


class ScanError(KomiError):
    """Raised when a source directory cannot be scanned safely."""


class EmptyVolumeError(ScanError):
    """Raised when a volume directory contains no supported images."""


class UnsupportedStructureError(ScanError):
    """Raised when nested directories could hide additional manga pages."""


class NoVolumesError(ScanError):
    """Raised when batch mode finds no immediate volume subdirectories."""


class CorruptImageError(ScanError):
    """Raised once every bad image in a volume has been identified."""

    def __init__(self, directory: Path, failures: list[tuple[Path, str]]) -> None:
        self.directory = directory
        self.failures = tuple(failures)
        details = "; ".join(
            f"{_display_path(path, directory)}: {reason}" for path, reason in failures
        )
        super().__init__(
            f"Corrupt or unsupported image files in '{directory}': {details}",
            code="scan.corrupt_images",
            params={"directory": directory, "details": details},
        )


@dataclass(frozen=True)
class ImageInfo:
    """Lightweight information about one source image."""

    source: Path
    format: str
    width: int
    height: int
    byte_size: int

    @property
    def extension(self) -> str:
        """Return the internal extension for the detected image format."""
        return IMAGE_FORMATS[self.format][0]

    @property
    def media_type(self) -> str:
        """Return the EPUB media type for the detected image format."""
        return IMAGE_FORMATS[self.format][1]


@dataclass(frozen=True)
class Volume:
    """One directory of naturally ordered, inspected images."""

    directory: Path
    images: tuple[ImageInfo, ...]


def natural_sort_key(value: str) -> NaturalSortKey:
    """Build a case-insensitive natural key with a deterministic text tie-break.

    Runs of ASCII digits compare numerically. Case-folded text compares before
    the original string, so equal numeric/case keys still have a stable order.
    """
    tokens: list[_NATURAL_TOKEN] = []
    for part in _DIGITS.split(value):
        if not part:
            continue
        if part.isdigit():
            tokens.append((0, int(part)))
        else:
            tokens.append((1, part.casefold()))
    return tuple(tokens), value


def scan_volume(directory: Path) -> Volume:
    """Inspect all supported images directly inside one volume directory."""
    directory = Path(directory)
    if not directory.exists():
        raise ScanError(
            f"Volume directory does not exist: '{directory}'.",
            code="scan.volume_missing",
            params={"path": directory},
        )
    if not directory.is_dir():
        raise ScanError(
            f"Volume path is not a directory: '{directory}'.",
            code="scan.volume_not_directory",
            params={"path": directory},
        )

    try:
        entries = list(directory.iterdir())
    except OSError as exc:
        raise ScanError(
            f"Could not read volume directory '{directory}': {exc}",
            code="scan.volume_unreadable",
            params={"path": directory, "message": str(exc)},
        ) from exc

    nested_images = _find_nested_image_directories(directory, entries)
    if nested_images:
        listed = ", ".join(str(path) for path in nested_images)
        raise UnsupportedStructureError(
            f"Nested image directories are not supported in volume '{directory}': "
            f"{listed}. Keep every page directly inside the volume directory.",
            code="scan.nested_image_dirs",
            params={"path": directory, "directories": listed},
        )

    image_paths = _sorted_paths(
        entry
        for entry in entries
        if entry.suffix.lower() in SUPPORTED_SUFFIXES and _is_file(entry)
    )
    if not image_paths:
        raise EmptyVolumeError(
            f"Volume directory '{directory}' contains no supported images "
            f"({', '.join(sorted(SUPPORTED_SUFFIXES))}).",
            code="scan.empty_volume",
            params={
                "path": directory,
                "formats": ", ".join(sorted(SUPPORTED_SUFFIXES)),
            },
        )

    images: list[ImageInfo] = []
    failures: list[tuple[Path, str]] = []
    for path in image_paths:
        try:
            byte_size = path.stat().st_size
            with Image.open(path) as image:
                detected_format = image.format
                width, height = image.size
                # Decoding exercises the complete stream without re-encoding it.
                image.load()
        except Exception as exc:
            failures.append((path, f"{type(exc).__name__}: {exc}"))
            continue

        if detected_format not in IMAGE_FORMATS:
            failures.append(
                (
                    path,
                    f"Unsupported image format {detected_format or 'unknown'}; "
                    "only JPEG and PNG are supported.",
                )
            )
            continue
        if width <= 0 or height <= 0:
            failures.append((path, f"Invalid image dimensions {width}x{height}."))
            continue
        images.append(
            ImageInfo(
                source=path,
                format=detected_format,
                width=width,
                height=height,
                byte_size=byte_size,
            )
        )

    if failures:
        raise CorruptImageError(directory, failures)
    return Volume(directory=directory, images=tuple(images))


def discover_volume_directories(
    source_root: Path,
    exclude: Path | None = None,
) -> list[Path]:
    """Return immediate volume directories in natural order.

    ``exclude`` is an output directory that must not be mistaken for a volume
    when it happens to sit directly beneath the selected source root.
    """
    source_root = Path(source_root)
    if not source_root.exists():
        raise ScanError(
            f"Source directory does not exist: '{source_root}'.",
            code="scan.source_missing",
            params={"path": source_root},
        )
    if not source_root.is_dir():
        raise ScanError(
            f"Source path is not a directory: '{source_root}'.",
            code="scan.source_not_directory",
            params={"path": source_root},
        )

    excluded = Path(exclude).resolve(strict=False) if exclude is not None else None
    try:
        candidates = [entry for entry in source_root.iterdir() if _is_dir(entry)]
    except OSError as exc:
        raise ScanError(
            f"Could not read source directory '{source_root}': {exc}",
            code="scan.source_unreadable",
            params={"path": source_root, "message": str(exc)},
        ) from exc

    volumes: list[Path] = []
    for candidate in _sorted_paths(candidates):
        if excluded is not None and candidate.resolve(strict=False) == excluded:
            continue
        volumes.append(candidate)
    if not volumes:
        raise NoVolumesError(
            f"No volume subdirectories found in '{source_root}'. "
            "Batch mode expects immediate subdirectories, one per volume.",
            code="scan.no_volumes",
            params={"path": source_root},
        )
    return volumes


def _sorted_paths(paths: Iterable[Path]) -> list[Path]:
    return sorted(paths, key=lambda path: natural_sort_key(path.name))


def _is_file(path: Path) -> bool:
    try:
        return path.is_file()
    except OSError:
        return False


def _is_dir(path: Path) -> bool:
    try:
        return path.is_dir()
    except OSError:
        return False


def _find_nested_image_directories(directory: Path, entries: list[Path]) -> list[Path]:
    """Find subdirectories containing images, including deeply nested images."""
    nested: list[Path] = []
    for entry in _sorted_paths(entry for entry in entries if _is_dir(entry)):
        if _contains_image(entry, directory):
            nested.append(entry.relative_to(directory))
    return nested


def _contains_image(directory: Path, volume_directory: Path) -> bool:
    def raise_walk_error(error: OSError) -> None:
        raise ScanError(
            f"Could not inspect nested directory under '{volume_directory}': {error}",
            code="scan.nested_inspection_failed",
            params={"path": volume_directory, "message": str(error)},
        ) from error

    for root, directories, files in os.walk(directory, onerror=raise_walk_error):
        directories.sort(key=natural_sort_key)
        for name in files:
            if Path(name).suffix.lower() in SUPPORTED_SUFFIXES:
                return True
    return False


def _display_path(path: Path, directory: Path) -> str:
    try:
        return str(path.relative_to(directory))
    except ValueError:
        return str(path)
