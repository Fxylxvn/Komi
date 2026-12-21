"""Regression tests for page selection, cover choice, and processed exports."""

from __future__ import annotations

from hashlib import sha256
from io import BytesIO
from pathlib import Path
from threading import Event
from xml.etree import ElementTree
from zipfile import ZIP_STORED, ZipFile

import pytest
from PIL import Image

import core.converter as converter
from core.archive import ArchiveValidationError
from core.cbz import validate_cbz
from core.converter import (
    ConversionCancelled,
    ConversionOptions,
    PageSelection,
    ResultStatus,
    convert,
)
from core.kepub import build_kepub, validate_kepub
from core.processing import (
    ProcessingSettings,
    apply_processing,
    encode_processed_image,
)
from core.scanner import Volume, scan_volume

_OPF = "http://www.idpf.org/2007/opf"


def _options(
    volume: Path,
    output: Path,
    selection: PageSelection | None,
    *,
    output_format: str = "kepub",
    verify: bool = False,
) -> ConversionOptions:
    return ConversionOptions(
        source=volume,
        series="Berserk",
        author="Kentaro Miura",
        output=output,
        output_format=output_format,
        page_selection=selection,
        verify=verify,
    )


def _kepub_images(path: Path) -> list[str]:
    with ZipFile(path) as archive:
        return [name for name in archive.namelist() if name.startswith("OEBPS/images/")]


def _manifest_items(
    path: Path,
) -> tuple[list[dict[str, str | None]], list[str], list[str]]:
    with ZipFile(path) as archive:
        document = ElementTree.fromstring(archive.read("OEBPS/content.opf"))
    namespace = {"o": _OPF}
    items = [
        {
            "id": item.get("id"),
            "href": item.get("href"),
            "properties": item.get("properties"),
        }
        for item in document.findall("o:manifest/o:item", namespace)
    ]
    spine = [
        item.get("idref") for item in document.findall("o:spine/o:itemref", namespace)
    ]
    legacy_cover = [
        meta.get("content")
        for meta in document.findall("o:metadata/o:meta", namespace)
        if meta.get("name") == "cover"
    ]
    return items, spine, legacy_cover


def _source_hashes(volume: Path) -> dict[str, str]:
    return {
        path.name: sha256(path.read_bytes()).hexdigest()
        for path in sorted(volume.iterdir())
        if path.is_file()
    }


def _processed_png(source: Path, settings: ProcessingSettings) -> bytes:
    with Image.open(source) as opened:
        opened.load()
        transformed = apply_processing(opened, settings)
    try:
        return encode_processed_image(transformed, settings, "PNG").data
    finally:
        transformed.close()


def test_kepub_reorders_and_excludes_with_original_bytes_and_a_separate_cover(
    sample_volume: Path, sample_metadata, tmp_path: Path
) -> None:
    scanned = scan_volume(sample_volume)
    before = _source_hashes(sample_volume)
    order = (3, 1, 2)
    selection = PageSelection(order=order, cover=1)
    output = tmp_path / "out"

    report = convert(
        _options(sample_volume, output, selection, verify=True), progress=lambda _: None
    )

    result = report.results[0]
    assert result.status is ResultStatus.CONVERTED
    assert result.pages == 3
    assert result.verified is True
    assert result.input_bytes == sum(scanned.images[index].byte_size for index in order)
    assert _source_hashes(sample_volume) == before
    archived = _kepub_images(result.output_path)
    assert [Path(name).suffix for name in archived] == [".jpg", ".png", ".jpg"]
    with ZipFile(result.output_path) as archive:
        assert [archive.read(name) for name in archived] == [
            scanned.images[index].source.read_bytes() for index in order
        ]
        assert all(
            info.compress_type == ZIP_STORED
            for info in archive.infolist()
            if info.filename in archived
        )
    items, spine, legacy_cover = _manifest_items(result.output_path)
    cover_items = [
        item for item in items if "cover-image" in (item["properties"] or "").split()
    ]
    assert [(item["id"], item["href"]) for item in cover_items] == [
        ("image-0002", "images/image_0002.png")
    ]
    assert legacy_cover == ["image-0002"]
    assert len(archived) == 3
    assert spine == ["page-0001", "page-0002", "page-0003"]


def test_cbz_respects_page_order_and_exclusions_using_original_stored_bytes(
    sample_volume: Path, tmp_path: Path
) -> None:
    scanned = scan_volume(sample_volume)
    order = (1, 3, 0)
    selection = PageSelection(order=order, cover=3)
    output = tmp_path / "out"

    report = convert(_options(sample_volume, output, selection, output_format="cbz"))
    result = report.results[0]

    assert result.status is ResultStatus.CONVERTED
    assert result.pages == 3
    assert result.input_bytes == sum(scanned.images[index].byte_size for index in order)
    with ZipFile(result.output_path) as archive:
        assert archive.namelist() == ["0001.png", "0002.jpg", "0003.jpg"]
        assert [archive.read(name) for name in archive.namelist()] == [
            scanned.images[index].source.read_bytes() for index in order
        ]
        assert all(info.compress_type == ZIP_STORED for info in archive.infolist())
    exported_volume = Volume(
        directory=sample_volume, images=tuple(scanned.images[index] for index in order)
    )
    validate_cbz(result.output_path, exported_volume)


def test_disabled_processing_is_a_true_passthrough_and_never_calls_the_image_pipeline(
    sample_volume: Path, tmp_path: Path, monkeypatch
) -> None:
    def must_not_process(*_args, **_kwargs):
        raise AssertionError("Disabled processing must not call apply_processing")

    monkeypatch.setattr(converter, "apply_processing", must_not_process)
    scanned = scan_volume(sample_volume)
    order = (2, 0)
    output = tmp_path / "out"

    report = convert(
        _options(
            sample_volume,
            output,
            PageSelection(order=order, cover=0, processing=ProcessingSettings()),
        )
    )

    result = report.results[0]
    assert result.status is ResultStatus.CONVERTED
    archived = _kepub_images(result.output_path)
    with ZipFile(result.output_path) as archive:
        assert [archive.read(name) for name in archived] == [
            scanned.images[index].source.read_bytes() for index in order
        ]


@pytest.mark.parametrize("output_format", ["kepub", "cbz"])
def test_processed_export_uses_lossless_png_from_the_same_preview_pipeline(
    sample_volume: Path, tmp_path: Path, sample_metadata, output_format: str
) -> None:
    scanned = scan_volume(sample_volume)
    before = _source_hashes(sample_volume)
    settings = ProcessingSettings(
        auto_crop=True,
        auto_crop_tolerance=8,
        auto_crop_safety=2,
        crop_left=2.0,
        crop_bottom=3.0,
        brightness=1.08,
        contrast=1.04,
        gamma=1.2,
        sharpness=1.15,
        grayscale=True,
        output_margin=1.5,
    )
    order = (3, 0, 2)
    selection = PageSelection(order=order, cover=0, processing=settings)
    output = tmp_path / f"out-{output_format}"

    report = convert(
        _options(
            sample_volume, output, selection, output_format=output_format, verify=True
        )
    )
    result = report.results[0]

    assert result.status is ResultStatus.CONVERTED
    assert result.pages == 3
    assert result.verified is True
    assert result.input_bytes == sum(scanned.images[index].byte_size for index in order)
    assert _source_hashes(sample_volume) == before
    expected = [
        _processed_png(scanned.images[index].source, settings) for index in order
    ]
    with ZipFile(result.output_path) as archive:
        if output_format == "kepub":
            names = [
                name for name in archive.namelist() if name.startswith("OEBPS/images/")
            ]
            assert names == [
                "OEBPS/images/image_0001.png",
                "OEBPS/images/image_0002.png",
                "OEBPS/images/image_0003.png",
            ]
        else:
            names = archive.namelist()
            assert names == ["0001.png", "0002.png", "0003.png"]
        assert [archive.read(name) for name in names] == expected
        if output_format == "kepub":
            assert all(
                info.compress_type == ZIP_STORED
                for info in archive.infolist()
                if info.filename in names
            )
        else:
            assert all(info.compress_type == ZIP_STORED for info in archive.infolist())
        for name in names:
            with Image.open(BytesIO(archive.read(name))) as image:
                assert image.format == "PNG"
                assert image.mode == "L"

    if output_format == "kepub":
        items, spine, legacy_cover = _manifest_items(result.output_path)
        cover_items = [
            item
            for item in items
            if "cover-image" in (item["properties"] or "").split()
        ]
        # cover=0 is at output position 2 for order (3, 0, 2); no duplicate copy.
        assert [item["id"] for item in cover_items] == ["image-0002"]
        assert legacy_cover == ["image-0002"]
        assert spine == ["page-0001", "page-0002", "page-0003"]


@pytest.mark.parametrize(
    "selection",
    [
        PageSelection(order=()),
        PageSelection(order=(0, 0)),
        PageSelection(order=(0, 99)),
        PageSelection(order=(-1, 0)),
        PageSelection(order=(0, 1), cover=2),
        PageSelection(order=(0, 1), cover=99),
        PageSelection(order=(False, 1)),
    ],
)
def test_invalid_page_selection_fails_without_publishing_or_leaving_temporary_archives(
    sample_volume: Path, tmp_path: Path, selection: PageSelection
) -> None:
    output = tmp_path / "out"

    report = convert(_options(sample_volume, output, selection))
    result = report.results[0]

    assert result.status is ResultStatus.FAILED
    assert result.message_code == "convert.invalid_page_selection"
    assert result.pages == 0
    assert not list(output.iterdir())
    assert not any("komi-processed-" in entry.name for entry in tmp_path.iterdir())


def test_processed_staging_directory_is_removed_after_success(
    sample_volume: Path, tmp_path: Path, monkeypatch
) -> None:
    created: list[Path] = []
    real_temporary_directory = converter.tempfile.TemporaryDirectory

    def recording_temporary_directory(*args, **kwargs):
        directory = real_temporary_directory(*args, **kwargs)
        created.append(Path(directory.name))
        return directory

    monkeypatch.setattr(
        converter.tempfile, "TemporaryDirectory", recording_temporary_directory
    )
    selection = PageSelection(
        order=(0, 1, 2), processing=ProcessingSettings(brightness=1.1)
    )

    report = convert(_options(sample_volume, tmp_path / "out", selection))

    assert report.results[0].status is ResultStatus.CONVERTED
    assert created and all(not path.exists() for path in created)


def test_processed_staging_and_temporary_archive_are_removed_after_a_build_failure(
    sample_volume: Path, tmp_path: Path, monkeypatch
) -> None:
    created: list[Path] = []
    real_temporary_directory = converter.tempfile.TemporaryDirectory

    def recording_temporary_directory(*args, **kwargs):
        directory = real_temporary_directory(*args, **kwargs)
        created.append(Path(directory.name))
        return directory

    def fail_build(*_args, **_kwargs):
        raise RuntimeError("simulated CBZ build failure")

    monkeypatch.setattr(
        converter.tempfile, "TemporaryDirectory", recording_temporary_directory
    )
    monkeypatch.setattr(converter, "build_cbz", fail_build)
    output = tmp_path / "out"
    selection = PageSelection(
        order=(0, 1),
        processing=ProcessingSettings(auto_crop=True, brightness=1.05),
    )

    report = convert(_options(sample_volume, output, selection, output_format="cbz"))
    result = report.results[0]

    assert result.status is ResultStatus.FAILED
    assert result.message_code == "common.unexpected_error"
    assert "simulated CBZ build failure" in result.message
    assert list(output.iterdir()) == []
    assert created and all(not path.exists() for path in created)


def test_cancellation_during_processing_cleans_staging_without_publishing(
    sample_volume: Path, tmp_path: Path, monkeypatch
) -> None:
    created: list[Path] = []
    real_temporary_directory = converter.tempfile.TemporaryDirectory
    real_apply = converter.apply_processing
    cancel = Event()
    calls = 0

    def recording_temporary_directory(*args, **kwargs):
        directory = real_temporary_directory(*args, **kwargs)
        created.append(Path(directory.name))
        return directory

    def cancel_after_second_page(image, settings):
        nonlocal calls
        calls += 1
        result = real_apply(image, settings)
        if calls == 2:
            cancel.set()
        return result

    monkeypatch.setattr(
        converter.tempfile, "TemporaryDirectory", recording_temporary_directory
    )
    monkeypatch.setattr(converter, "apply_processing", cancel_after_second_page)
    output = tmp_path / "out"
    selection = PageSelection(
        order=(0, 1, 2, 3), processing=ProcessingSettings(brightness=1.1)
    )

    with pytest.raises(ConversionCancelled):
        convert(_options(sample_volume, output, selection), cancel=cancel)

    assert calls == 2
    assert list(output.iterdir()) == []
    assert created and all(not path.exists() for path in created)


def test_kepub_cover_index_supports_nonfirst_covers_and_rejects_invalid_indexes(
    scanned_sample: Volume, sample_metadata, tmp_path: Path
) -> None:
    path = tmp_path / "cover.epub"

    build_kepub(path, scanned_sample, sample_metadata, "rtl", cover_index=2)
    validate_kepub(path, scanned_sample, sample_metadata, "rtl", cover_index=2)
    items, spine, legacy_cover = _manifest_items(path)
    assert [
        item["id"]
        for item in items
        if "cover-image" in (item["properties"] or "").split()
    ] == ["image-0003"]
    assert legacy_cover == ["image-0003"]
    assert spine == [f"page-{number:04d}" for number in range(1, 5)]
    with pytest.raises(ArchiveValidationError):
        validate_kepub(path, scanned_sample, sample_metadata, "rtl", cover_index=0)
    with pytest.raises(ValueError):
        build_kepub(
            tmp_path / "bad.epub", scanned_sample, sample_metadata, "rtl", cover_index=4
        )
    with pytest.raises(ArchiveValidationError):
        validate_kepub(path, scanned_sample, sample_metadata, "rtl", cover_index=-1)
