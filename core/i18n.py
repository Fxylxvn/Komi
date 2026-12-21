"""Flat JSON localization catalogs shared by the GUI and its Python backend."""

from __future__ import annotations

from functools import lru_cache
import json
from pathlib import Path
import re


DEFAULT_UI_LANGUAGE = "en"
SUPPORTED_UI_LANGUAGES = ("en", "pl")
UI_LANGUAGE_NAMES = {"en": "English", "pl": "Polski"}

_LOCALE_DIRECTORY = Path(__file__).resolve().parent.parent / "ui" / "locales"
_PLACEHOLDER = re.compile(r"\{\{(\w+)\}\}")


def locale_directory() -> Path:
    return _LOCALE_DIRECTORY


def normalize_language(language: object) -> str:
    return (
        language
        if isinstance(language, str) and language in SUPPORTED_UI_LANGUAGES
        else DEFAULT_UI_LANGUAGE
    )


@lru_cache(maxsize=None)
def _read_catalog(language: str) -> dict[str, str]:
    path = _LOCALE_DIRECTORY / f"{language}.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {
        key: value
        for key, value in data.items()
        if isinstance(key, str) and isinstance(value, str)
    }


def catalog(language: str = DEFAULT_UI_LANGUAGE) -> dict[str, str]:
    """Return a merged catalog: English fallbacks overlaid by the selected locale."""
    normalized = normalize_language(language)
    merged = _read_catalog(DEFAULT_UI_LANGUAGE).copy()
    if normalized != DEFAULT_UI_LANGUAGE:
        merged.update(_read_catalog(normalized))
    return merged


def translate(language: str, key: str, **params: object) -> str:
    """Translate one key and replace ``{{name}}`` placeholders safely.

    Single braces are intentionally left alone so template examples such as
    ``{series}`` and ``{volume:02}`` remain readable in validation messages.
    """
    strings = catalog(language)
    template = strings.get(key)
    if template is None:
        template = _read_catalog(DEFAULT_UI_LANGUAGE).get(key, key)

    def replace(match: re.Match[str]) -> str:
        name = match.group(1)
        return str(params[name]) if name in params else match.group(0)

    return _PLACEHOLDER.sub(replace, template)


def translate_plural(language: str, key: str, count: int, **params: object) -> str:
    """Translate a count-dependent phrase using English or Polish plural rules."""
    normalized = normalize_language(language)
    if normalized == "pl":
        if count == 1:
            category = "one"
        elif count % 10 in (2, 3, 4) and count % 100 not in (12, 13, 14):
            category = "few"
        else:
            category = "many" if isinstance(count, int) else "other"
    else:
        category = "one" if count == 1 else "other"
    strings = catalog(normalized)
    for candidate in (f"{key}.{category}", f"{key}.other", key):
        if candidate in strings:
            return translate(normalized, candidate, count=count, **params)
    return key
