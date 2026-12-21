"""Tests for the local English/Polish catalogs and the tiny translation helper."""

from __future__ import annotations

import json
from pathlib import Path
import re

import pytest

from core.i18n import (
    DEFAULT_UI_LANGUAGE,
    SUPPORTED_UI_LANGUAGES,
    catalog,
    locale_directory,
    normalize_language,
    translate,
    translate_plural,
)

ROOT = Path(__file__).resolve().parent.parent


def _catalogs() -> tuple[dict[str, str], dict[str, str]]:
    en = json.loads((locale_directory() / "en.json").read_text(encoding="utf-8"))
    pl = json.loads((locale_directory() / "pl.json").read_text(encoding="utf-8"))
    return en, pl


def _has_key(catalog: dict[str, str], key: str) -> bool:
    return key in catalog or any(existing.startswith(f"{key}.") for existing in catalog)


def test_locale_files_exist_in_the_local_ui_directory() -> None:
    assert locale_directory() == ROOT / "ui" / "locales"
    assert SUPPORTED_UI_LANGUAGES == ("en", "pl")
    assert DEFAULT_UI_LANGUAGE == "en"
    en, pl = _catalogs()
    assert len(en) > 300 and len(pl) == len(en)
    assert set(en) == set(pl)


def test_catalogs_have_nonempty_strings_and_matching_placeholders() -> None:
    en, pl = _catalogs()
    placeholders = re.compile(r"\{\{(\w+)\}\}")
    for key in en:
        assert isinstance(en[key], str) and en[key].strip(), key
        assert isinstance(pl[key], str) and pl[key].strip(), key
        assert set(placeholders.findall(en[key])) == set(
            placeholders.findall(pl[key])
        ), key


def test_every_static_html_translation_key_exists_in_both_languages() -> None:
    html = (ROOT / "ui" / "index.html").read_text(encoding="utf-8")
    keys = set(
        re.findall(r'data-i18n(?:-aria|-title|-placeholder)?="([a-zA-Z0-9_.]+)"', html)
    )
    en, pl = _catalogs()

    assert keys
    assert sorted(key for key in keys if not _has_key(en, key)) == []
    assert sorted(key for key in keys if not _has_key(pl, key)) == []


def test_every_literal_javascript_translation_key_exists_in_both_languages() -> None:
    javascript = (ROOT / "ui" / "app.js").read_text(encoding="utf-8")
    keys = set(re.findall(r'\btp?\("([a-zA-Z][a-zA-Z0-9_.]+)"', javascript))
    en, pl = _catalogs()

    assert keys
    for key in keys:
        if (
            key == "conflict.message"
        ):  # plural base: conflict.message.one/other/few/many
            continue
        assert _has_key(en, key), key
        assert _has_key(pl, key), key
    for field in (
        "auto_crop",
        "auto_crop_tolerance",
        "auto_crop_safety",
        "crop_top",
        "crop_bottom",
        "crop_left",
        "crop_right",
        "brightness",
        "contrast",
        "gamma",
        "sharpness",
        "grayscale",
        "output_margin",
    ):
        assert f"processing.field.{field}" in en
        assert f"processing.field.{field}" in pl


def test_backend_error_codes_and_controller_notices_have_translations() -> None:
    files = [ROOT / "gui.py", *(ROOT / "core").glob("*.py")]
    text = "\n".join(path.read_text(encoding="utf-8") for path in files)
    keys = set(re.findall(r'code="([a-z][a-z0-9_.]+)"', text))
    keys |= set(re.findall(r'"(processing\.error\.[a-z_]+)"', text))
    keys |= set(re.findall(r'self\._tp?\("([a-z][a-z0-9_.]+)"', text))
    en, pl = _catalogs()

    assert keys
    for key in keys:
        assert _has_key(en, key), key
        assert _has_key(pl, key), key


def test_translation_placeholders_are_substituted_without_touching_template_braces() -> (
    None
):
    english = translate(
        "en",
        "validation.template_unsupported_field",
        field="publisher",
    )
    polish = translate("pl", "validation.template_unsupported_field", field="publisher")

    assert english == (
        "Unsupported title field 'publisher'. Only {series} and {volume} are allowed."
    )
    assert "{series}" in polish and "{volume}" in polish and "publisher" in polish
    assert "{{" not in english and "{{" not in polish
    # Unknown placeholders stay visible instead of crashing the interface.
    assert translate("en", "notice.import_failed_path", name="x") == "x: {{message}}"


def test_translation_language_normalization_and_missing_key_fallback() -> None:
    assert normalize_language("pl") == "pl"
    assert normalize_language("en") == "en"
    assert normalize_language("de") == "en"
    assert normalize_language(None) == "en"
    assert translate("pl", "editor.title") == "Edytor woluminu"
    assert translate("en", "editor.title") == "Volume editor"
    assert translate("pl", "definitely.missing.key") == "definitely.missing.key"
    assert catalog("pl")["editor.title"] == "Edytor woluminu"


@pytest.mark.parametrize(
    ("language", "count", "expected"),
    [
        ("en", 0, "0 volumes"),
        ("en", 1, "1 volume"),
        ("en", 2, "2 volumes"),
        ("pl", 0, "0 woluminów"),
        ("pl", 1, "1 wolumin"),
        ("pl", 2, "2 woluminy"),
        ("pl", 4, "4 woluminy"),
        ("pl", 5, "5 woluminów"),
        ("pl", 12, "12 woluminów"),
        ("pl", 14, "14 woluminów"),
        ("pl", 22, "22 woluminy"),
        ("pl", 25, "25 woluminów"),
    ],
)
def test_plural_helpers_follow_english_and_polish_rules(
    language: str, count: int, expected: str
) -> None:
    assert translate_plural(language, "unit.volume", count) == expected


def test_polish_interface_and_polish_book_metadata_are_separate_catalog_concepts() -> (
    None
):
    en, pl = _catalogs()
    assert en["dialog.interfaceLanguage"] == "Interface language"
    assert pl["dialog.interfaceLanguage"] == "Język interfejsu"
    assert pl["settings.language"] == "Język"
    # Book-language names are UI strings too and have Polish translations.
    assert pl["language.en"] == "Angielski"
    assert pl["language.pl"] == "Polski"
