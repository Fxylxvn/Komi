"""Book metadata, title templates, and Windows-safe output names."""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from string import Formatter

from .errors import KomiError

DEFAULT_TITLE_TEMPLATE = "{series} - Tom {volume:02}"
DEFAULT_LANGUAGE = "pl"

_ALLOWED_BOOK_FIELDS = frozenset({"series", "volume"})
_LANGUAGE_TAG = re.compile(
    r"^(?:[A-Za-z]{2,8}(?:-[A-Za-z0-9]{1,8})*|x(?:-[A-Za-z0-9]{1,8})+)$"
)

_INVALID_FILENAME_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f\x7f]')
_WINDOWS_RESERVED_NAMES = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{number}" for number in "123456789"}
    | {f"LPT{number}" for number in "123456789"}
)


class InvalidMetadataError(KomiError):
    """Raised when required metadata is empty or cannot be represented."""


class InvalidTitleTemplateError(KomiError):
    """Raised when a title template uses an unsupported expression."""


@dataclass(frozen=True)
class BookMetadata:
    """Metadata embedded in one generated publication."""

    identifier: str
    title: str
    author: str
    language: str
    series: str
    series_position: int
    modified: str


def validate_metadata_values(
    series: str, author: str, language: str
) -> tuple[str, str, str]:
    """Validate and trim user-provided series, author, and language values."""
    series = validate_text(series, "Series")
    author = validate_text(author, "Author")
    language = validate_text(language, "Language")
    if not _LANGUAGE_TAG.fullmatch(language):
        raise InvalidMetadataError(
            "Language must be a BCP 47 tag such as 'pl', 'en', or 'ja-JP'; "
            f"got {language!r}.",
            code="validation.language_tag",
            params={"language": language},
        )
    return series, author, language


def validate_text(value: str, field_name: str) -> str:
    """Reject empty values and characters that XML 1.0 cannot represent."""
    if not isinstance(value, str):
        raise InvalidMetadataError(
            f"{field_name} must be text.",
            code="validation.text_required",
            params={"field": field_name},
        )
    _check_xml_characters(value, field_name, InvalidMetadataError)
    value = value.strip()
    if not value:
        raise InvalidMetadataError(
            f"{field_name} must not be empty.",
            code="validation.field_required",
            params={"field": field_name},
        )
    return value


def validate_title_template(template: str) -> None:
    """Allow only the ``series`` and ``volume`` replacement fields."""
    if not isinstance(template, str) or not template.strip():
        raise InvalidTitleTemplateError(
            "Title template must not be empty.", code="validation.template_empty"
        )
    _check_xml_characters(template, "Title template", InvalidTitleTemplateError)

    used_fields: set[str] = set()
    try:
        parsed = list(Formatter().parse(template))
    except ValueError as exc:
        raise InvalidTitleTemplateError(
            f"Invalid title template: {exc}",
            code="validation.template_invalid",
            params={"detail": exc},
        ) from exc

    for _literal, field_name, format_spec, conversion in parsed:
        if field_name is None:
            continue
        if field_name not in _ALLOWED_BOOK_FIELDS:
            raise InvalidTitleTemplateError(
                f"Unsupported title field '{{{field_name}}}'. "
                "Only {series} and {volume} are allowed.",
                code="validation.template_unsupported_field",
                params={"field": field_name},
            )
        if conversion:
            raise InvalidTitleTemplateError(
                f"Conversions such as '!{conversion}' are not supported in title templates.",
                code="validation.template_conversion",
                params={"conversion": conversion},
            )
        if format_spec and ("{" in format_spec or "}" in format_spec):
            raise InvalidTitleTemplateError(
                "Nested replacement fields in format specifiers are not supported.",
                code="validation.template_nested_fields",
            )
        used_fields.add(field_name)

    if not used_fields:
        raise InvalidTitleTemplateError(
            "Title template must contain {series}, {volume}, or both.",
            code="validation.template_no_fields",
        )

    try:
        _render_title(template, "Sample Series", 1)
    except (KeyError, IndexError, ValueError) as exc:
        raise InvalidTitleTemplateError(
            f"Invalid title template format: {exc}",
            code="validation.template_invalid_format",
            params={"detail": exc},
        ) from exc


def generate_title(
    series: str, volume: int, template: str = DEFAULT_TITLE_TEMPLATE
) -> str:
    """Render a validated title template for one volume number."""
    validate_title_template(template)
    title = _render_title(template, series, volume)
    return validate_text(title, "Generated title")


def create_book_metadata(
    series: str,
    author: str,
    language: str,
    volume: int,
    title_template: str = DEFAULT_TITLE_TEMPLATE,
    *,
    book_id: uuid.UUID | None = None,
    modified: datetime | None = None,
) -> BookMetadata:
    """Create metadata for one publication, including a fresh UUID by default."""
    series, author, language = validate_metadata_values(series, author, language)
    if isinstance(volume, bool) or not isinstance(volume, int) or volume < 1:
        raise InvalidMetadataError(
            "Volume number must be a positive integer.",
            code="validation.volume_positive",
        )
    if not isinstance(title_template, str):
        raise InvalidTitleTemplateError(
            "Title template must be text.", code="validation.template_text"
        )
    validate_title_template(title_template)
    title = validate_text(
        _render_title(title_template, series, volume), "Generated title"
    )

    if modified is None:
        modified_time = datetime.now(timezone.utc).replace(microsecond=0)
    elif modified.tzinfo is None:
        raise InvalidMetadataError(
            "Modification timestamp must include a timezone.",
            code="validation.modified_timezone",
        )
    else:
        modified_time = modified.astimezone(timezone.utc).replace(microsecond=0)

    identifier = f"urn:uuid:{book_id if book_id is not None else uuid.uuid4()}"
    return BookMetadata(
        identifier=identifier,
        title=title,
        author=author,
        language=language,
        series=series,
        series_position=volume,
        modified=modified_time.strftime("%Y-%m-%dT%H:%M:%SZ"),
    )


def sanitize_filename(name: str, max_utf16_units: int | None = None) -> str:
    """Make a title safe as one Windows filename component.

    Invalid characters become underscores. Reserved device names are prefixed
    with an underscore, and trailing spaces and periods are removed. Unicode
    characters are kept as-is unless a caller supplies a UTF-16 length limit.
    """
    cleaned = _INVALID_FILENAME_CHARS.sub("_", name)
    if max_utf16_units is not None:
        if max_utf16_units < 1:
            raise ValueError("Filename length limit must be positive.")
        cleaned = _truncate_utf16(cleaned, max_utf16_units)
    cleaned = cleaned.rstrip(" .")

    if not cleaned:
        cleaned = "book"
        if max_utf16_units is not None:
            cleaned = _truncate_utf16(cleaned, max_utf16_units) or "_"
    if _is_windows_reserved(cleaned):
        if max_utf16_units is None:
            cleaned = "_" + cleaned
        else:
            cleaned = ("_" + _truncate_utf16(cleaned, max_utf16_units - 1)).rstrip(" .")
    return cleaned


def filename_for_title(
    title: str,
    suffix: str,
    *,
    max_utf16_units: int = 255,
) -> str:
    """Return a sanitized title filename that fits one Windows component."""
    if not suffix.startswith(".") or "/" in suffix or "\\" in suffix:
        raise ValueError("Suffix must be a simple filename extension.")
    available = max_utf16_units - _utf16_length(suffix)
    if available < 1:
        raise ValueError("Suffix is too long for the filename limit.")
    return sanitize_filename(title, max_utf16_units=available) + suffix


def _render_title(template: str, series: str, volume: int) -> str:
    # The fields were restricted by validate_title_template; no other mapping
    # keys or attribute access are available here.
    return template.format_map({"series": series, "volume": volume})


def _check_xml_characters(
    value: str, field_name: str, error_type: type[KomiError]
) -> None:
    for position, character in enumerate(value):
        codepoint = ord(character)
        valid = (
            codepoint in (0x09, 0x0A, 0x0D)
            or 0x20 <= codepoint <= 0xD7FF
            or 0xE000 <= codepoint <= 0xFFFD
            or 0x10000 <= codepoint <= 0x10FFFF
        )
        if not valid:
            raise error_type(
                f"{field_name} contains a character that XML 1.0 cannot represent "
                f"(U+{codepoint:04X} at position {position + 1}).",
                code="validation.invalid_xml_character",
                params={
                    "field": field_name,
                    "codepoint": f"U+{codepoint:04X}",
                    "position": position + 1,
                },
            )


def _utf16_length(value: str) -> int:
    return len(value.encode("utf-16-le")) // 2


def _truncate_utf16(value: str, max_units: int) -> str:
    if max_units <= 0:
        return ""
    used = 0
    kept: list[str] = []
    for character in value:
        units = _utf16_length(character)
        if used + units > max_units:
            break
        kept.append(character)
        used += units
    return "".join(kept)


def _is_windows_reserved(name: str) -> bool:
    stem = name.split(".", 1)[0].rstrip(" ").upper()
    return stem in _WINDOWS_RESERVED_NAMES
