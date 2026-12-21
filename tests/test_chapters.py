"""Nested chapter scanning, EPUB3 chapter navigation, and exporter integration."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from xml.etree import ElementTree
from zipfile import ZipFile

import pytest
from PIL import Image

from core.converter import ConversionOptions, PageSelection, ResultStatus, convert
from core.kepub import (
    NAVIGATION_PATH,
    build_kepub,
    chapter_display_name,
    validate_kepub,
)
from core.scanner import scan_volume

XHTML = "http://www.w3.org/1999/xhtml"
EPUB = "http://www.idpf.org/2007/ops"


def _chapter_volume(tmp_path: Path, make_image) -> Path:
    volume = tmp_path / "Berserk Vol 36"
    # One direct image before the chapter folders.
    make_image(volume / "cover.jpg", size=(140, 200))
    # Deliberately non-padded and non-lexical chapter names.
    for chapter, pages in (
        ("363", ["001.jpg", "002.jpg"]),
        ("361", ["001.jpg", "002.jpg"]),
        ("362", ["002.jpg", "001.jpg"]),
    ):
        for page in pages:
            make_image(volume / chapter / page, size=(100, 150))
    (volume / "empty chapter").mkdir()
    return volume


def _toc_links(archive_path: Path) -> list[tuple[str, str]]:
    with ZipFile(archive_path) as archive:
        raw = archive.read(NAVIGATION_PATH).decode("utf-8")
        root = ElementTree.fromstring(raw)
    toc = next(
        nav
        for nav in root.findall(f".//{{{XHTML}}}nav")
        if nav.get(f"{{{EPUB}}}type") == "toc"
    )
    return [
        (link.get("href"), link.text or "") for link in toc.findall(f".//{{{XHTML}}}a")
    ]


def test_epub3_toc_lists_direct_pages_then_chapters_linking_to_first_pages(
    tmp_path: Path, make_image, sample_metadata
) -> None:
    volume_dir = _chapter_volume(tmp_path, make_image)
    scanned = scan_volume(volume_dir)
    assert [(image.chapter, image.source.name) for image in scanned.images] == [
        (None, "cover.jpg"),
        ("361", "001.jpg"),
        ("361", "002.jpg"),
        ("362", "001.jpg"),
        ("362", "002.jpg"),
        ("363", "001.jpg"),
        ("363", "002.jpg"),
    ]
    metadata = replace(sample_metadata, language="en")
    path = tmp_path / "chaptered.kepub.epub"

    build_kepub(path, scanned, metadata, "rtl")
    validate_kepub(path, scanned, metadata, "rtl")

    assert _toc_links(path) == [
        ("pages/page_0001.xhtml", metadata.title),
        ("pages/page_0002.xhtml", "Chapter 361"),
        ("pages/page_0004.xhtml", "Chapter 362"),
        ("pages/page_0006.xhtml", "Chapter 363"),
    ]
    with ZipFile(path) as archive:
        assert (
            len(
                [name for name in archive.namelist() if name.startswith("OEBPS/pages/")]
            )
            == 7
        )
        assert (
            len(
                [
                    name
                    for name in archive.namelist()
                    if name.startswith("OEBPS/images/")
                ]
            )
            == 7
        )
        assert 'epub:type="toc"' in archive.read(NAVIGATION_PATH).decode("utf-8")


def test_flat_navigation_is_a_real_page_toc_and_keeps_first_entry_title(
    scanned_sample, sample_metadata, tmp_path: Path
) -> None:
    path = tmp_path / "flat.kepub.epub"
    build_kepub(path, scanned_sample, sample_metadata, "rtl")
    validate_kepub(path, scanned_sample, sample_metadata, "rtl")

    assert _toc_links(path) == [
        ("pages/page_0001.xhtml", sample_metadata.title),
        ("pages/page_0002.xhtml", "Strona 2"),
        ("pages/page_0003.xhtml", "Strona 3"),
        ("pages/page_0004.xhtml", "Strona 4"),
    ]


@pytest.mark.parametrize(
    ("language", "name", "expected"),
    [
        ("en", "361", "Chapter 361"),
        ("pl", "361", "Rozdział 361"),
        ("pl-PL", "2", "Rozdział 2"),
        ("de", "12", "Kapitel 12"),
        ("fr", "3", "Chapitre 3"),
        ("es", "4", "Capítulo 4"),
        ("it", "5", "Capitolo 5"),
        ("ja", "361", "第361章"),
        ("en", "Prologue", "Prologue"),
        ("pl", "36A", "36A"),
        ("pl", "001 prologue", "001 prologue"),
        ("en-GB", "Extra", "Extra"),
    ],
)
def test_numeric_chapter_names_get_the_book_language_prefix(
    language: str, name: str, expected: str
) -> None:
    assert chapter_display_name(name, language) == expected


def test_toc_after_reorder_and_exclusion_skips_empty_chapters_and_uses_first_included_page(
    tmp_path: Path, make_image
) -> None:
    volume_dir = _chapter_volume(tmp_path, make_image)
    scanned = scan_volume(volume_dir)
    # After exclusions: chapter362 first page, chapter363 first page, then
    # the direct cover that originally followed all chapter pages.
    selection = PageSelection(order=(3, 5, 0), cover=0)
    output = tmp_path / "out"
    options = ConversionOptions(
        source=volume_dir,
        series="Berserk",
        author="Komi",
        language="pl",
        output=output,
        page_selection=selection,
    )

    report = convert(options)
    result = report.results[0]

    assert result.status is ResultStatus.CONVERTED
    assert result.pages == 3
    path = result.output_path
    assert _toc_links(path) == [
        ("pages/page_0001.xhtml", "Rozdział 362"),
        ("pages/page_0002.xhtml", "Rozdział 363"),
        ("pages/page_0003.xhtml", "Strona 3"),
    ]
    with ZipFile(path) as archive:
        names = archive.namelist()
        pages = [name for name in names if name.startswith("OEBPS/pages/")]
        images = [name for name in names if name.startswith("OEBPS/images/")]
        assert len(pages) == 3 and len(images) == 3
        assert [archive.read(name) for name in sorted(images)] == [
            scanned.images[index].source.read_bytes() for index in (3, 5, 0)
        ]
        package = ElementTree.fromstring(archive.read("OEBPS/content.opf"))
    namespace = {"o": "http://www.idpf.org/2007/opf"}
    spine = [
        item.get("idref") for item in package.findall("o:spine/o:itemref", namespace)
    ]
    assert spine == ["page-0001", "page-0002", "page-0003"]
    # No artificial chapter separator pages or separator images were inserted.
    assert not any(
        "chapter" in name.lower() or "separator" in name.lower() for name in names
    )


def test_cbz_keeps_the_same_chapter_reading_order_and_exclusions(
    tmp_path: Path, make_image
) -> None:
    volume_dir = _chapter_volume(tmp_path, make_image)
    scanned = scan_volume(volume_dir)
    selection = PageSelection(order=(3, 5, 0), cover=0)
    report = convert(
        ConversionOptions(
            source=volume_dir,
            series="Berserk",
            author="Komi",
            language="pl",
            output=tmp_path / "out",
            output_format="cbz",
            page_selection=selection,
        )
    )

    result = report.results[0]
    assert result.status is ResultStatus.CONVERTED
    with ZipFile(result.output_path) as archive:
        assert archive.namelist() == ["0001.jpg", "0002.jpg", "0003.jpg"]
        assert [archive.read(name) for name in archive.namelist()] == [
            scanned.images[index].source.read_bytes() for index in (3, 5, 0)
        ]


def test_chapter_pages_stay_identical_bytes_with_original_quality(
    tmp_path: Path, make_image, sample_metadata
) -> None:
    volume_dir = _chapter_volume(tmp_path, make_image)
    scanned = scan_volume(volume_dir)
    path = tmp_path / "chapters.kepub.epub"
    build_kepub(path, scanned, sample_metadata, "rtl")
    with ZipFile(path) as archive:
        for index, image in enumerate(scanned.images, start=1):
            assert (
                archive.read(f"OEBPS/images/image_{index:04d}.jpg")
                == image.source.read_bytes()
            )
            with Image.open(image.source) as original:
                assert original.format == "JPEG"
