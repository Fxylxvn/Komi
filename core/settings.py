"""Small JSON preferences file for the desktop application."""

from __future__ import annotations

import json
import os
import sys
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path

from .i18n import DEFAULT_UI_LANGUAGE, SUPPORTED_UI_LANGUAGES
from .metadata import (
    DEFAULT_LANGUAGE,
    DEFAULT_TITLE_TEMPLATE,
    InvalidMetadataError,
    InvalidTitleTemplateError,
    validate_metadata_values,
    validate_title_template,
)

THEMES = ("dark", "light", "system")
OUTPUT_FORMATS = ("kepub", "cbz")
DIRECTIONS = ("rtl", "ltr")


@dataclass(frozen=True)
class Preferences:
    """Preferences persisted between launches; queues and metadata are not included."""

    theme: str = "dark"
    ui_language: str = DEFAULT_UI_LANGUAGE
    output_format: str = "kepub"
    direction: str = "rtl"
    language: str = DEFAULT_LANGUAGE
    title_template: str = DEFAULT_TITLE_TEMPLATE
    last_output_directory: str = ""
    verify: bool = False
    open_output_after: bool = False

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


def default_settings_path() -> Path:
    """Return the per-user settings location, preferring LOCALAPPDATA on Windows."""
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA")
        if not base:
            base = str(Path.home() / "AppData" / "Local")
        return Path(base) / "Komi" / "settings.json"
    if sys.platform == "darwin":
        return (
            Path.home() / "Library" / "Application Support" / "Komi" / "settings.json"
        )
    base = os.environ.get("XDG_CONFIG_HOME")
    root = Path(base) if base else Path.home() / ".config"
    return root / "Komi" / "settings.json"


def load_preferences(path: Path | None = None) -> tuple[Preferences, str | None]:
    """Load preferences, returning safe defaults and a notice on invalid data.

    Invalid values are recovered field by field so one bad preference does not
    discard the other valid settings. Unknown keys are ignored for forwards
    compatibility.
    """
    settings_path = Path(path) if path is not None else default_settings_path()
    try:
        text = settings_path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return Preferences(), None
    except OSError as exc:
        return (
            Preferences(),
            f"Could not read saved settings; defaults were used: {exc}",
        )

    try:
        data = json.loads(text)
    except (json.JSONDecodeError, ValueError):
        return (
            Preferences(),
            "Saved settings were not valid JSON; defaults were restored.",
        )
    if not isinstance(data, dict):
        return (
            Preferences(),
            "Saved settings were not a JSON object; defaults were restored.",
        )

    defaults = Preferences()
    updates: dict[str, object] = {}
    invalid = False
    for key in defaults.to_dict():
        if key not in data:
            continue
        value = data[key]
        if _valid_preference(key, value):
            updates[key] = value
        else:
            invalid = True

    warning = (
        "Some saved settings were invalid and have been reset to safe defaults."
        if invalid
        else None
    )
    return Preferences(**updates), warning


def save_preferences(preferences: Preferences, path: Path | None = None) -> None:
    """Write preferences atomically using a temporary file in the same directory."""
    if not isinstance(preferences, Preferences):
        raise TypeError("preferences must be a Preferences instance")
    settings_path = Path(path) if path is not None else default_settings_path()
    settings_path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(preferences.to_dict(), ensure_ascii=False, indent=2) + "\n"

    descriptor, temporary_name = tempfile.mkstemp(
        prefix=".settings-",
        suffix=".tmp",
        dir=settings_path.parent,
    )
    os.close(descriptor)
    temporary_path = Path(temporary_name)
    try:
        temporary_path.write_text(text, encoding="utf-8", newline="\n")
        os.replace(temporary_path, settings_path)
    except BaseException:
        temporary_path.unlink(missing_ok=True)
        raise


def _valid_preference(key: str, value: object) -> bool:
    if key == "theme":
        return isinstance(value, str) and value in THEMES
    if key == "ui_language":
        return isinstance(value, str) and value in SUPPORTED_UI_LANGUAGES
    if key == "output_format":
        return isinstance(value, str) and value in OUTPUT_FORMATS
    if key == "direction":
        return isinstance(value, str) and value in DIRECTIONS
    if key == "language":
        if not isinstance(value, str) or not value:
            return False
        try:
            validate_metadata_values("Series", "Author", value)
        except InvalidMetadataError:
            return False
        return True
    if key == "title_template":
        if not isinstance(value, str) or not value.strip():
            return False
        try:
            validate_title_template(value)
        except InvalidTitleTemplateError:
            return False
        return True
    if key == "last_output_directory":
        return isinstance(value, str)
    if key in {"verify", "open_output_after"}:
        return type(value) is bool
    return False
