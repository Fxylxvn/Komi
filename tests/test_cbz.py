"""Tests for lossless CBZ archive naming, bytes, and validation."""

from __future__ import annotations

import zipfile
from hashlib import sha256
from pathlib import Path

import pytest

from core.archive import ArchiveValidationError
from core.cbz import build_cbz, image_entry_names, validate_cbz
from core.scanner import ImageInfo, Volume


@pytest.fixture
def cbz_path(tmp_path: Path, scanned_sample: Volume) -> Path:
    path = tmp_path / "out" / "book.cbz"
    path.parent.mkdir()
    build_cbz(path, scanned_sample)
    return path


def _rewrite(
    source: Path,
    destination: Path,
    *,
    extra: dict[str, bytes] | None = None,
    deflate_images: bool = False,
) -> Path:
    with (
        zipfile.ZipFile(source) as original,
        zipfile.ZipFile(destination, "w") as changed,
    ):
        for info in original.infolist():
            new_info = zipfile.ZipInfo(info.filename, date_time=info.date_time)
            new_info.compress_type = (
                zipfile.ZIP_DEFLATED if deflate_images else info.compress_type
            )
            changed.writestr(new_info, original.read(info.filename))
        for name, data in (extra or {}).items():
            changed.writestr(name, data)
    return destination


def test_cbz_is_a_valid_zip_with_zero_padded_page_order(cbz_path: Path) -> None:
    with zipfile.ZipFile(cbz_path) as archive:
        assert archive.testzip() is None
        assert archive.namelist() == [
            "0001.jpg",
            "0002.png",
            "0003.jpg",
            "0004.jpg",
        ]
        assert all(not info.is_dir() for info in archive.infolist())
        assert all(
            info.compress_type == zipfile.ZIP_STORED for info in archive.infolist()
        )
        assert all("/" not in name and "\\" not in name for name in archive.namelist())
        assert "ComicInfo.xml" not in archive.namelist()


def test_cbz_preserves_each_image_byte_for_byte(
    cbz_path: Path, scanned_sample: Volume
) -> None:
    names = image_entry_names(scanned_sample)
    with zipfile.ZipFile(cbz_path) as archive:
        assert archive.namelist() == list(names)
        for name, image in zip(names, scanned_sample.images):
            original_digest = sha256(image.source.read_bytes()).hexdigest()
            archived_digest = sha256(archive.read(name)).hexdigest()
            assert archived_digest == original_digest
            assert archive.getinfo(name).file_size == image.source.stat().st_size
        assert len(names) == len(set(names)) == len(scanned_sample.images) == 4


def test_entry_names_use_actual_formats_and_expand_padding_when_needed() -> None:
    images = tuple(
        ImageInfo(
            source=Path(f"source-{index}.bin"),
            format="JPEG" if index % 2 else "PNG",
            width=10,
            height=20,
            byte_size=123,
        )
        for index in range(1, 10001)
    )
    volume = Volume(directory=Path("unused"), images=images)

    names = image_entry_names(volume)

    assert len(names) == 10000
    assert names[0] == "00001.jpg"
    assert names[1] == "00002.png"
    assert names[-1] == "10000.png"
    assert len(set(names)) == 10000


def test_validator_rejects_extra_entries_or_compressed_images(
    cbz_path: Path, scanned_sample: Volume, tmp_path: Path
) -> None:
    validate_cbz(cbz_path, scanned_sample)

    with_extra = _rewrite(
        cbz_path,
        tmp_path / "extra.cbz",
        extra={"ComicInfo.xml": b"<ComicInfo/>"},
    )
    with pytest.raises(ArchiveValidationError, match="expected zero-padded image list"):
        validate_cbz(with_extra, scanned_sample)

    deflated = _rewrite(cbz_path, tmp_path / "deflated.cbz", deflate_images=True)
    with pytest.raises(ArchiveValidationError, match="not stored without compression"):
        validate_cbz(deflated, scanned_sample)


def test_validator_rejects_a_truncated_or_non_zip_file(
    cbz_path: Path, scanned_sample: Volume, tmp_path: Path
) -> None:
    broken = tmp_path / "broken.cbz"
    broken.write_bytes(cbz_path.read_bytes()[:200])

    with pytest.raises(ArchiveValidationError):
        validate_cbz(broken, scanned_sample)
