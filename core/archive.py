"""Shared ZIP helpers for lossless archive creation and verification."""

from __future__ import annotations

import os
import shutil
import tempfile
import zipfile
from collections.abc import Callable, Sequence
from hashlib import sha256
from pathlib import Path
from typing import BinaryIO

from .errors import KomiError

COPY_BUFFER_SIZE = 1024 * 1024

# A fixed timestamp makes generated archives independent of source file dates.
ZIP_TIMESTAMP = (1980, 1, 1, 0, 0, 0)


class ArchiveValidationError(KomiError):
    """Raised when a generated archive fails its structural checks."""


class VerificationError(KomiError):
    """Raised when an archived image does not match its source image."""


def _zip_info(name: str, compression: int) -> zipfile.ZipInfo:
    info = zipfile.ZipInfo(name, date_time=ZIP_TIMESTAMP)
    info.compress_type = compression
    info.external_attr = 0o100644 << 16
    return info


def add_bytes(
    archive: zipfile.ZipFile,
    archive_name: str,
    data: bytes,
    compression: int,
) -> None:
    """Add a small in-memory resource to an archive."""
    archive.writestr(_zip_info(archive_name, compression), data)


def add_file(
    archive: zipfile.ZipFile,
    archive_name: str,
    source: Path,
    compression: int,
) -> None:
    """Stream a file into an archive without loading it all into memory."""
    info = _zip_info(archive_name, compression)
    with source.open("rb") as source_stream, archive.open(info, "w") as target_stream:
        shutil.copyfileobj(source_stream, target_stream, COPY_BUFFER_SIZE)


def create_temporary_archive(destination: Path) -> Path:
    """Create an empty temporary file beside its eventual destination."""
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=".komi-",
        suffix=".tmp",
        dir=destination.parent,
    )
    os.close(descriptor)
    return Path(temporary_name)


def discard_temporary(path: Path) -> None:
    """Remove an unpublished archive; a missing file is already clean."""
    path.unlink(missing_ok=True)


def publish_archive(temporary: Path, destination: Path, overwrite: bool) -> None:
    """Publish a completed archive without overwriting unless requested.

    On Windows, os.rename fails when the destination exists. On other systems
    a hard link provides the same no-overwrite guarantee. Filesystems without
    hard-link support fall back to an exclusive copy followed by cleanup.
    """
    if overwrite:
        os.replace(temporary, destination)
        return

    if os.name == "nt":
        os.rename(temporary, destination)
        return

    try:
        os.link(temporary, destination)
    except FileExistsError:
        raise
    except OSError:
        if destination.exists():
            raise FileExistsError(
                f"Output file already exists: {destination}"
            ) from None
        _copy_without_overwrite(temporary, destination)
    else:
        temporary.unlink()


def _copy_without_overwrite(temporary: Path, destination: Path) -> None:
    """Fallback for filesystems that do not support hard links."""
    try:
        with (
            temporary.open("rb") as source_stream,
            destination.open("xb") as target_stream,
        ):
            shutil.copyfileobj(source_stream, target_stream, COPY_BUFFER_SIZE)
            target_stream.flush()
            os.fsync(target_stream.fileno())
    except BaseException:
        destination.unlink(missing_ok=True)
        raise
    temporary.unlink()


def sha256_file(path: Path) -> str:
    """Return the SHA-256 digest of a file, reading it in chunks."""
    with path.open("rb") as stream:
        return _sha256_stream(stream)


def _sha256_stream(stream: BinaryIO) -> str:
    digest = sha256()
    while chunk := stream.read(COPY_BUFFER_SIZE):
        digest.update(chunk)
    return digest.hexdigest()


def verify_images(
    archive_path: Path,
    images: Sequence[tuple[Path, str]],
    progress: Callable[[int, int], None] | None = None,
) -> None:
    """Compare each original image with its archived copy using SHA-256."""
    total = len(images)
    try:
        with zipfile.ZipFile(archive_path) as archive:
            names = set(archive.namelist())
            for current, (source, archive_name) in enumerate(images, start=1):
                if archive_name not in names:
                    raise VerificationError(
                        f"Cannot verify page {current}: archive entry '{archive_name}' is missing.",
                        code="verify.missing_entry",
                        params={"page": current, "archive_name": archive_name},
                    )
                source_digest = sha256_file(source)
                with archive.open(archive_name) as archived_stream:
                    archived_digest = _sha256_stream(archived_stream)
                if source_digest != archived_digest:
                    raise VerificationError(
                        f"SHA-256 mismatch on page {current}: '{source}' does not match "
                        f"archived entry '{archive_name}'.",
                        code="verify.mismatch",
                        params={
                            "page": current,
                            "source": source,
                            "archive_name": archive_name,
                        },
                    )
                if progress is not None:
                    progress(current, total)
    except VerificationError:
        raise
    except (OSError, RuntimeError, zipfile.BadZipFile) as exc:
        raise VerificationError(
            f"Could not verify '{archive_path}': {exc}",
            code="verify.failed",
            params={"path": archive_path, "message": str(exc)},
        ) from exc
