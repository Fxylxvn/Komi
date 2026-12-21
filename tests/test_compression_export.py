"""v0.2.1 exporter integration tests for compression modes and passthrough."""

from __future__ import annotations

from pathlib import Path
from zipfile import ZIP_STORED, ZipFile

import pytest
from PIL import Image

import core.converter as converter
from core.converter import ConversionOptions, PageSelection, ResultStatus, convert
from core.processing import (
    ProcessingSettings,
    apply_processing,
    encode_processed_image,
)
from core.scanner import scan_volume


def _options(
    source: Path,
    output: Path,
    selection: PageSelection | None,
    *,
    output_format: str = "cbz",
):
    return ConversionOptions(
        source=source,
        series="Compression Test",
        author="Komi",
        output=output,
        output_format=output_format,
        page_selection=selection,
        verify=True,
    )


def _image_entries(archive: ZipFile, output_format: str) -> list[str]:
    if output_format == "kepub":
        return [name for name in archive.namelist() if name.startswith("OEBPS/images/")]
    return archive.namelist()


@pytest.mark.parametrize(
    "processing",
    [
        ProcessingSettings(compression_mode="smart"),
        ProcessingSettings(
            compression_mode="custom", custom_format="jpeg", jpeg_quality=50
        ),
        ProcessingSettings(compression_mode="custom", custom_format="png"),
    ],
)
@pytest.mark.parametrize("output_format", ["kepub", "cbz"])
def test_disabled_processing_always_retains_original_bytes_even_with_lossy_choices(
    sample_volume: Path,
    tmp_path: Path,
    processing: ProcessingSettings,
    output_format: str,
) -> None:
    scanned = scan_volume(sample_volume)
    before = {image.source: image.source.read_bytes() for image in scanned.images}
    output = tmp_path / "out"
    selection = PageSelection(processing=processing)

    report = convert(
        _options(sample_volume, output, selection, output_format=output_format)
    )
    result = report.results[0]

    assert result.status is ResultStatus.CONVERTED
    archived_paths = (
        [
            f"OEBPS/images/image_{index:04d}.{image.extension}"
            for index, image in enumerate(scanned.images, start=1)
        ]
        if output_format == "kepub"
        else [
            f"{index:04d}.{image.extension}"
            for index, image in enumerate(scanned.images, start=1)
        ]
    )
    with ZipFile(result.output_path) as archive:
        assert _image_entries(archive, output_format) == archived_paths
        assert [archive.read(name) for name in archived_paths] == [
            before[image.source] for image in scanned.images
        ]
        assert all(
            info.compress_type == ZIP_STORED
            for info in archive.infolist()
            if info.filename in archived_paths
        )


@pytest.mark.parametrize("compression_mode", ["lossless", "smart", "custom"])
def test_noop_processing_keeps_original_bytes_even_for_jpeg_policy(
    tmp_path: Path, make_image, monkeypatch, compression_mode: str
) -> None:
    volume = tmp_path / "grayscale-already-L"
    make_image(volume / "001.jpg", mode="L")
    make_image(volume / "002.png", mode="L")
    scanned = scan_volume(volume)
    before = {image.source: image.source.read_bytes() for image in scanned.images}
    created: list[Path] = []
    real_temporary_directory = converter.tempfile.TemporaryDirectory

    def recording_temporary_directory(*args, **kwargs):
        directory = real_temporary_directory(*args, **kwargs)
        created.append(Path(directory.name))
        return directory

    monkeypatch.setattr(
        converter.tempfile, "TemporaryDirectory", recording_temporary_directory
    )
    processing = ProcessingSettings(
        grayscale=True,
        compression_mode=compression_mode,
        custom_format="jpeg",
        jpeg_quality=60,
    )
    output = tmp_path / f"out-{compression_mode}"
    report = convert(
        _options(
            volume,
            output,
            PageSelection(order=(0, 1), processing=processing),
            output_format="cbz",
        )
    )
    result = report.results[0]

    assert result.status is ResultStatus.CONVERTED
    assert result.verified is True
    assert created == []  # no staging directory was even needed
    with ZipFile(result.output_path) as archive:
        assert archive.namelist() == ["0001.jpg", "0002.png"]
        assert [archive.read(name) for name in archive.namelist()] == [
            before[image.source] for image in scanned.images
        ]
    assert [image.source.read_bytes() for image in scanned.images] == [
        before[image.source] for image in scanned.images
    ]


@pytest.mark.parametrize("output_format", ["kepub", "cbz"])
def test_smart_mode_exports_png_sources_as_png_and_jpeg_sources_as_quality_95_jpeg(
    sample_volume: Path, tmp_path: Path, output_format: str
) -> None:
    scanned = scan_volume(sample_volume)
    before = {image.source: image.source.read_bytes() for image in scanned.images}
    processing = ProcessingSettings(compression_mode="smart", brightness=1.08)
    output = tmp_path / f"out-{output_format}"

    report = convert(
        _options(
            sample_volume,
            output,
            PageSelection(
                order=tuple(range(len(scanned.images))), processing=processing
            ),
            output_format=output_format,
        )
    )
    result = report.results[0]

    assert result.status is ResultStatus.CONVERTED and result.verified is True
    expected = []
    for image in scanned.images:
        with Image.open(image.source) as opened:
            opened.load()
            processed = apply_processing(opened, processing)
        try:
            encoded = encode_processed_image(processed, processing, image.format)
            expected.append(encoded.data)
            assert encoded.format == ("JPEG" if image.format == "JPEG" else "PNG")
        finally:
            processed.close()
    with ZipFile(result.output_path) as archive:
        entries = _image_entries(archive, output_format)
        expected_extensions = [
            ".jpg" if image.format == "JPEG" else ".png" for image in scanned.images
        ]
        assert [Path(name).suffix for name in entries] == expected_extensions
        assert [archive.read(name) for name in entries] == expected
        assert all(
            info.compress_type == ZIP_STORED
            for info in archive.infolist()
            if info.filename in entries
        )
    assert [image.source.read_bytes() for image in scanned.images] == [
        before[image.source] for image in scanned.images
    ]


@pytest.mark.parametrize(
    ("custom_format", "quality", "expected_extension", "expected_format"),
    [
        ("jpeg", 80, ".jpg", "JPEG"),
        ("jpeg", 95, ".jpg", "JPEG"),
        ("png", 80, ".png", "PNG"),
    ],
)
def test_custom_mode_exports_the_chosen_format_and_quality(
    tmp_path: Path,
    make_volume,
    custom_format: str,
    quality: int,
    expected_extension: str,
    expected_format: str,
) -> None:
    volume = make_volume("Custom Entropy")
    scanned = scan_volume(volume)
    before = {image.source: image.source.read_bytes() for image in scanned.images}
    processing = ProcessingSettings(
        compression_mode="custom",
        custom_format=custom_format,
        jpeg_quality=quality,
        brightness=1.06,
        crop_left=2,
    )

    report = convert(
        _options(
            volume,
            tmp_path / f"out-{custom_format}-{quality}",
            PageSelection(
                order=tuple(range(len(scanned.images))), processing=processing
            ),
            output_format="cbz",
        )
    )
    result = report.results[0]

    assert result.status is ResultStatus.CONVERTED and result.verified is True
    with ZipFile(result.output_path) as archive:
        names = archive.namelist()
        assert names == [
            f"{index:04d}{expected_extension}"
            for index in range(1, len(scanned.images) + 1)
        ]
        for name, image in zip(names, scanned.images):
            with Image.open(image.source) as opened:
                opened.load()
                processed = apply_processing(opened, processing)
            try:
                encoded = encode_processed_image(processed, processing, image.format)
                assert encoded.format == expected_format
                assert archive.read(name) == encoded.data
            finally:
                processed.close()
        assert archive.testzip() is None
    assert [image.source.read_bytes() for image in scanned.images] == [
        before[image.source] for image in scanned.images
    ]
