"""Tests for titles, metadata, templates, and Windows filename safety."""

import re
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID

import pytest

from core.metadata import (
    DEFAULT_TITLE_TEMPLATE,
    InvalidMetadataError,
    InvalidTitleTemplateError,
    create_book_metadata,
    filename_for_title,
    generate_title,
    sanitize_filename,
    validate_metadata_values,
    validate_text,
    validate_title_template,
)


def test_default_title_includes_padded_volume() -> None:
    assert DEFAULT_TITLE_TEMPLATE == "{series} - Tom {volume:02}"
    assert generate_title("Berserk", 1) == "Berserk - Tom 01"
    assert generate_title("Berserk", 30) == "Berserk - Tom 30"


@pytest.mark.parametrize(
    ("template", "expected"),
    [
        ("{series} Vol. {volume:02}", "Berserk Vol. 07"),
        ("{series} - {volume:03}", "Berserk - 007"),
        ("{series} #{volume}", "Berserk #7"),
        ("{volume:04} — {series}", "0007 — Berserk"),
        ("{series} / {volume:02d}", "Berserk / 07"),
    ],
)
def test_custom_title_templates(template: str, expected: str) -> None:
    validate_title_template(template)
    assert generate_title("Berserk", 7, template) == expected


@pytest.mark.parametrize(
    "template",
    [
        "",
        "   ",
        "literal only",
        "{{series}}",
        "{publisher}",
        "{}",
        "{0}",
        "{series.upper}",
        "{series[0]}",
        "{series.__class__}",
        "{series!r}",
        "{volume!s}",
        "{volume:{width}}",
        "{series",
        "{series} {",
        "{series} - {volume:zz}",
        "{series:d}",
    ],
)
def test_invalid_title_templates_are_rejected(template: str) -> None:
    with pytest.raises(InvalidTitleTemplateError):
        validate_title_template(template)


def test_create_metadata_uses_unique_uuid_and_utc_timestamp() -> None:
    first = create_book_metadata("Berserk", "Kentaro Miura", "pl", 1)
    second = create_book_metadata("Berserk", "Kentaro Miura", "pl", 1)

    assert first.identifier.startswith("urn:uuid:")
    UUID(first.identifier.removeprefix("urn:uuid:"))
    assert first.identifier != second.identifier
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", first.modified)
    parsed = datetime.fromisoformat(first.modified.replace("Z", "+00:00"))
    assert parsed.tzinfo is not None
    assert parsed.utcoffset() == timezone.utc.utcoffset(parsed)
    assert first.title == "Berserk - Tom 01"
    assert first.series == "Berserk"
    assert first.series_position == 1
    assert first.author == "Kentaro Miura"
    assert first.language == "pl"


def test_xml_special_characters_remain_literal_metadata() -> None:
    series = "Berserk & <Saga> \"Żółć\" 'x'"
    author = "A & B <C> 三浦建太郎"
    metadata = create_book_metadata(
        series,
        author,
        "pl",
        volume=12,
        title_template="{series} [{volume:02}]",
        book_id=UUID("12345678-1234-5678-1234-567812345678"),
        modified=datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc),
    )

    assert metadata.title == f"{series} [12]"
    assert metadata.author == author
    assert metadata.series == series
    assert metadata.series_position == 12
    assert metadata.modified == "2026-01-02T03:04:05Z"


def test_unicode_polish_and_japanese_metadata() -> None:
    polish = create_book_metadata("Żółć i żółw", "Jan Kowalski-Nowak", "pl", 2)
    assert polish.title == "Żółć i żółw - Tom 02"
    assert polish.author == "Jan Kowalski-Nowak"
    assert polish.series_position == 2

    japanese = create_book_metadata(
        "ベルセルク",
        "三浦 建太郎",
        "ja",
        30,
        title_template="{series} 第{volume:03}巻",
    )
    assert japanese.title == "ベルセルク 第030巻"
    assert japanese.author == "三浦 建太郎"
    assert japanese.language == "ja"


@pytest.mark.parametrize(
    ("series", "author", "language"),
    [
        ("", "Author", "pl"),
        ("Series", "   ", "pl"),
        ("Series", "Author", ""),
        ("Series", "Author", "not a language tag"),
        ("Series", "Author", "123"),
        ("Bad\x00Series", "Author", "pl"),
    ],
)
def test_invalid_metadata_is_rejected(series: str, author: str, language: str) -> None:
    with pytest.raises(InvalidMetadataError):
        validate_metadata_values(series, author, language)


def test_invalid_control_characters_and_volume_numbers_are_rejected() -> None:
    with pytest.raises(InvalidMetadataError, match="XML 1.0"):
        validate_text("Bad\x01value", "Title")
    with pytest.raises(InvalidMetadataError, match="positive integer"):
        create_book_metadata("Series", "Author", "pl", 0)
    with pytest.raises(InvalidMetadataError, match="positive integer"):
        create_book_metadata("Series", "Author", "pl", True)  # type: ignore[arg-type]
    with pytest.raises(InvalidMetadataError, match="timezone"):
        create_book_metadata(
            "Series", "Author", "pl", 1, modified=datetime(2026, 1, 1, 0, 0, 0)
        )


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("Berserk - Tom 01", "Berserk - Tom 01"),
        ("Title with spaces", "Title with spaces"),
        ('A/B\\C:D*E?F"G<H>I|J', "A_B_C_D_E_F_G_H_I_J"),
        ("CON", "_CON"),
        ("con", "_con"),
        ("PRN", "_PRN"),
        ("AUX.txt", "_AUX.txt"),
        ("NUL", "_NUL"),
        ("COM1", "_COM1"),
        ("lpt9.backup", "_lpt9.backup"),
        ("COM0", "COM0"),
        ("Title. . ", "Title"),
        ("Title...", "Title"),
        ("...", "book"),
        ("", "book"),
        ("Line\nBreak\tTitle", "Line_Break_Title"),
        ("Bad\x00Name", "Bad_Name"),
        ("../evil", ".._evil"),
    ],
)
def test_windows_filename_sanitization(title: str, expected: str) -> None:
    result = sanitize_filename(title)
    assert result == expected
    assert not re.search(r'[<>:"/\\|?*\x00-\x1f\x7f]', result)
    assert not result.endswith((" ", "."))
    assert Path(result).name == result


def test_generated_suffix_and_reserved_name_are_combined() -> None:
    assert filename_for_title("CON", ".kepub.epub") == "_CON.kepub.epub"
    assert filename_for_title("Berserk - Tom 01", ".cbz") == "Berserk - Tom 01.cbz"
    assert filename_for_title("CON", ".cbz") == "_CON.cbz"


def test_long_unicode_filenames_fit_windows_utf16_limits() -> None:
    base_name = sanitize_filename("😀" * 200, max_utf16_units=244)
    assert base_name == "😀" * 122
    full_name = filename_for_title("😀" * 200, ".kepub.epub")
    assert full_name.endswith(".kepub.epub")
    assert len(full_name.encode("utf-16-le")) // 2 <= 255
    assert full_name == "😀" * 122 + ".kepub.epub"

    long_ascii = filename_for_title("x" * 500, ".kepub.epub")
    assert len(long_ascii.encode("utf-16-le")) // 2 == 255
    assert long_ascii.endswith(".kepub.epub")
    with pytest.raises(ValueError):
        sanitize_filename("title", max_utf16_units=0)
