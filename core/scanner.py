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
    chapter: str | None = None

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
    """Inspect one volume, including direct images and chapter subdirectories.

    Direct images come first. Immediate chapter folders follow in natural
    order, with their images sorted naturally within each chapter. Each
    ImageInfo keeps its original chapter name so editor reordering and
    exclusion can be reflected in EPUB navigation.
    """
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

    images: list[ImageInfo] = []
    failures: list[tuple[Path, str]] = []
    _inspect_image_paths(
        _supported_image_files(entries), chapter=None, images=images, failures=failures
    )
    chapter_dirs = _sorted_paths(entry for entry in entries if _is_dir(entry))
    for chapter_dir in chapter_dirs:
        try:
            chapter_entries = list(chapter_dir.iterdir())
        except OSError as exc:
            raise ScanError(
                f"Could not read chapter directory '{chapter_dir}': {exc}",
                code="scan.chapter_unreadable",
                params={"path": chapter_dir, "message": str(exc)},
            ) from exc
        nested_images = _find_nested_image_directories(chapter_dir, chapter_entries)
        if nested_images:
            listed = ", ".join(str(path) for path in nested_images)
            raise UnsupportedStructureError(
                f"Nested image directories inside chapter '{chapter_dir.name}' are "
                f"not supported in volume '{directory}': {listed}. Keep chapter "
                "images directly inside the chapter folder.",
                code="scan.nested_chapter_dirs",
                params={
                    "path": directory,
                    "chapter": chapter_dir.name,
                    "directories": listed,
                },
            )
        _inspect_image_paths(
            _supported_image_files(chapter_entries),
            chapter=chapter_dir.name,
            images=images,
            failures=failures,
        )

    if not images and not failures:
        raise EmptyVolumeError(
            f"Volume directory '{directory}' contains no supported images "
            f"({', '.join(sorted(SUPPORTED_SUFFIXES))}).",
            code="scan.empty_volume",
            params={
                "path": directory,
                "formats": ", ".join(sorted(SUPPORTED_SUFFIXES)),
            },
        )

    if failures:
        raise CorruptImageError(directory, failures)
    return Volume(directory=directory, images=tuple(images))


def _supported_image_files(entries: Iterable[Path]) -> list[Path]:
    return _sorted_paths(
        entry
        for entry in entries
        if entry.suffix.lower() in SUPPORTED_SUFFIXES and _is_file(entry)
    )


def _inspect_image_paths(
    image_paths: list[Path],
    *,
    chapter: str | None,
    images: list[ImageInfo],
    failures: list[tuple[Path, str]],
) -> None:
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
                chapter=chapter,
            )
        )


def has_direct_images(directory: Path) -> bool:
    """Whether the directory itself contains a supported image file."""
    try:
        return any(
            entry.suffix.lower() in SUPPORTED_SUFFIXES and _is_file(entry)
            for entry in Path(directory).iterdir()
        )
    except OSError:
        return False


def contains_supported_images(directory: Path) -> bool:
    """Whether any supported image exists at or below the given directory."""
    try:
        for _root, directories, files in os.walk(directory):
            directories.sort(key=natural_sort_key)
            if any(Path(name).suffix.lower() in SUPPORTED_SUFFIXES for name in files):
                return True
    except OSError:
        return False
    return False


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
