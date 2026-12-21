"""Tests for natural ordering, image inspection, and volume discovery."""

from pathlib import Path

import pytest
from PIL import Image

from core.scanner import (
    CorruptImageError,
    EmptyVolumeError,
    NoVolumesError,
    ScanError,
    UnsupportedStructureError,
    contains_supported_images,
    discover_volume_directories,
    has_direct_images,
    natural_sort_key,
    scan_volume,
)


def test_natural_sort_key_orders_numbers_by_value() -> None:
    names = ["10.jpg", "2.jpg", "100.jpg", "1.jpg", "11.jpg", "3.jpg"]
    assert sorted(names, key=natural_sort_key) == [
        "1.jpg",
        "2.jpg",
        "3.jpg",
        "10.jpg",
        "11.jpg",
        "100.jpg",
    ]


def test_natural_sort_key_handles_leading_zeros_and_suffixes() -> None:
    names = [
        "10.jpg",
        "010.jpg",
        "10a.jpg",
        "2b.jpg",
        "2.jpg",
        "002.jpg",
        "02.jpg",
        "1.jpg",
        "01.jpg",
        "001.jpg",
    ]
    assert sorted(names, key=natural_sort_key) == [
        "001.jpg",
        "01.jpg",
        "1.jpg",
        "002.jpg",
        "02.jpg",
        "2.jpg",
        "2b.jpg",
        "010.jpg",
        "10.jpg",
        "10a.jpg",
    ]


def test_natural_sort_key_has_a_deterministic_case_tie_break() -> None:
    names = ["page 2.jpg", "PAGE 2.JPG", "Page 02.jpg", "page 2.JPG"]
    expected = ["PAGE 2.JPG", "Page 02.jpg", "page 2.JPG", "page 2.jpg"]
    assert sorted(names, key=natural_sort_key) == expected
    assert sorted(reversed(names), key=natural_sort_key) == expected


def test_scan_mixed_formats_uses_actual_format_and_dimensions(scanned_sample) -> None:
    assert [image.source.name for image in scanned_sample.images] == [
        "1.jpg",
        "2.PNG",
        "3.jpg",
        "10.JPEG",
    ]
    assert [image.format for image in scanned_sample.images] == [
        "JPEG",
        "PNG",
        "JPEG",
        "JPEG",
    ]
    assert [(image.width, image.height) for image in scanned_sample.images] == [
        (120, 180),
        (180, 120),
        (140, 210),
        (100, 150),
    ]
    assert [image.extension for image in scanned_sample.images] == [
        "jpg",
        "png",
        "jpg",
        "jpg",
    ]
    assert [image.media_type for image in scanned_sample.images] == [
        "image/jpeg",
        "image/png",
        "image/jpeg",
        "image/jpeg",
    ]
    for image in scanned_sample.images:
        assert image.byte_size == image.source.stat().st_size


def test_scan_handles_unicode_spaces_and_multiple_numbers(
    tmp_path: Path, make_image
) -> None:
    directory = tmp_path / "第01話 巻"
    make_image(directory / "第01話 02.PNG", mode="RGBA")
    make_image(directory / "第01話 1.JPG")
    make_image(directory / "第01話 10.jpeg")
    make_image(directory / "żółta strona 3.JPEG")

    volume = scan_volume(directory)

    assert [image.source.name for image in volume.images] == [
        "żółta strona 3.JPEG",
        "第01話 1.JPG",
        "第01話 02.PNG",
        "第01話 10.jpeg",
    ]
    assert [image.format for image in volume.images] == ["JPEG", "JPEG", "PNG", "JPEG"]


def test_scan_detects_format_by_content_not_by_extension(
    tmp_path: Path, make_image
) -> None:
    make_image(tmp_path / "actually_png.jpg", image_format="PNG")
    make_image(tmp_path / "actually_jpeg.png", image_format="JPEG")

    volume = scan_volume(tmp_path)

    assert [image.source.name for image in volume.images] == [
        "actually_jpeg.png",
        "actually_png.jpg",
    ]
    assert [image.format for image in volume.images] == ["JPEG", "PNG"]
    assert [image.extension for image in volume.images] == ["jpg", "png"]


def test_empty_directory_and_unrelated_files_raise_a_clear_error(
    tmp_path: Path, make_image
) -> None:
    (tmp_path / "Thumbs.db").write_bytes(b"unrelated")
    (tmp_path / "desktop.ini").write_text("unrelated", encoding="utf-8")
    (tmp_path / ".DS_Store").write_bytes(b"unrelated")
    (tmp_path / "notes.txt").write_text("not a page", encoding="utf-8")
    (tmp_path / "older.cbz").write_bytes(b"not an input archive")
    (tmp_path / "extras").mkdir()
    (tmp_path / "extras" / "readme.txt").write_text("no images here", encoding="utf-8")

    with pytest.raises(EmptyVolumeError, match="contains no supported images"):
        scan_volume(tmp_path)

    directory = tmp_path / "volume"
    make_image(directory / "1.jpg")
    make_image(directory / "2.png", mode="RGBA")
    (directory / "Thumbs.db").write_bytes(b"ignored")
    (directory / "notes.txt").write_text("ignored", encoding="utf-8")
    (directory / "previous.cbz").write_bytes(b"ignored")
    volume = scan_volume(directory)
    assert [image.source.name for image in volume.images] == ["1.jpg", "2.png"]


def test_corrupt_and_disguised_files_are_all_reported(
    tmp_path: Path, make_image
) -> None:
    directory = tmp_path / "broken-volume"
    good_path = make_image(directory / "001.jpg")
    (directory / "002.jpg").write_bytes(b"this is not an image")
    good_bytes = good_path.read_bytes()
    (directory / "003.jpg").write_bytes(good_bytes[: len(good_bytes) // 2])
    Image.new("RGB", (20, 20), "white").save(directory / "004.png", format="GIF")

    with pytest.raises(CorruptImageError) as caught:
        scan_volume(directory)

    error = caught.value
    assert [path.name for path, _reason in error.failures] == [
        "002.jpg",
        "003.jpg",
        "004.png",
    ]
    assert error.directory == directory
    message = str(error)
    for name in ("002.jpg", "003.jpg", "004.png"):
        assert name in message
    assert "Unsupported image format GIF" in message


def test_direct_images_then_natural_chapters_then_natural_images_with_duplicate_names(
    tmp_path: Path, make_image
) -> None:
    volume = tmp_path / "Berserk Vol 36"
    make_image(volume / "cover 10.jpg")
    make_image(volume / "cover 2.jpg")
    for chapter, pages in (
        ("10", ["001.jpg"]),
        ("2", ["010.jpg", "2.jpg", "001.jpg"]),
        ("1", ["10.png", "2.jpg"]),
    ):
        for page in pages:
            make_image(
                volume / chapter / page, mode="RGBA" if page.endswith(".png") else "RGB"
            )
    (volume / "empty chapter").mkdir()

    scanned = scan_volume(volume)

    assert [(image.chapter, image.source.name) for image in scanned.images] == [
        (None, "cover 2.jpg"),
        (None, "cover 10.jpg"),
        ("1", "2.jpg"),
        ("1", "10.png"),
        ("2", "001.jpg"),
        ("2", "2.jpg"),
        ("2", "010.jpg"),
        ("10", "001.jpg"),
    ]
    assert len({image.source for image in scanned.images}) == len(scanned.images) == 8
    assert [image.chapter for image in scanned.images[:2]] == [None, None]
    assert has_direct_images(volume) is True
    assert contains_supported_images(volume) is True
    assert has_direct_images(volume / "1") is True
    assert contains_supported_images(volume / "empty chapter") is False


def test_chapter_only_volume_preserves_the_user_example(
    tmp_path: Path, make_image
) -> None:
    volume = tmp_path / "Berserk Vol 36"
    make_image(volume / "361" / "001.jpg")
    make_image(volume / "361" / "002.jpg")
    make_image(volume / "362" / "001.jpg")
    make_image(volume / "362" / "002.jpg")
    make_image(volume / "363" / "001.jpg")

    scanned = scan_volume(volume)

    assert [(image.chapter, image.source.name) for image in scanned.images] == [
        ("361", "001.jpg"),
        ("361", "002.jpg"),
        ("362", "001.jpg"),
        ("362", "002.jpg"),
        ("363", "001.jpg"),
    ]
    assert has_direct_images(volume) is False
    assert contains_supported_images(volume) is True


def test_deeper_nesting_inside_a_chapter_is_rejected(
    tmp_path: Path, make_image
) -> None:
    deeper = tmp_path / "deeper-volume"
    make_image(deeper / "chapter 2" / "extra" / "010.png", mode="RGBA")

    with pytest.raises(UnsupportedStructureError, match="chapter 2") as caught:
        scan_volume(deeper)

    assert "Nested image directories inside chapter" in str(caught.value)
    assert "chapter 2" in str(caught.value)


def test_corrupt_image_inside_a_chapter_reports_its_relative_path(
    tmp_path: Path, make_image
) -> None:
    volume = tmp_path / "chaptered"
    make_image(volume / "361" / "001.jpg")
    (volume / "361" / "002.jpg").write_bytes(b"not an image")

    with pytest.raises(CorruptImageError) as caught:
        scan_volume(volume)

    assert [
        path.relative_to(volume).as_posix() for path, _reason in caught.value.failures
    ] == ["361/002.jpg"]


def test_batch_discovery_uses_natural_order_and_excludes_output(tmp_path: Path) -> None:
    for name in ("Tom 10", "Tom 2", "Tom 1", "Output"):
        (tmp_path / name).mkdir()
    (tmp_path / "Output" / "old.cbz").write_bytes(b"not a volume")
    (tmp_path / "notes.txt").write_text("ignored", encoding="utf-8")

    directories = discover_volume_directories(tmp_path, exclude=tmp_path / "Output")

    assert [directory.name for directory in directories] == ["Tom 1", "Tom 2", "Tom 10"]
    with pytest.raises(NoVolumesError, match="No volume subdirectories"):
        discover_volume_directories(tmp_path / "Output", exclude=tmp_path / "Output")


def test_scan_errors_for_missing_and_non_directory_paths(tmp_path: Path) -> None:
    with pytest.raises(ScanError, match="does not exist"):
        scan_volume(tmp_path / "missing")

    file_path = tmp_path / "not-a-directory.txt"
    file_path.write_text("text", encoding="utf-8")
    with pytest.raises(ScanError, match="not a directory"):
        scan_volume(file_path)
    with pytest.raises(ScanError, match="not a directory"):
        discover_volume_directories(file_path)
