"""Tests for the small persistent preferences store."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from core import settings
from core.metadata import DEFAULT_TITLE_TEMPLATE
from core.settings import Preferences, load_preferences, save_preferences


def test_missing_settings_file_returns_defaults_without_a_warning(
    tmp_path: Path,
) -> None:
    preferences, warning = load_preferences(tmp_path / "Komi" / "settings.json")

    assert preferences == Preferences()
    assert preferences.theme == "dark"
    assert preferences.ui_language == "en"
    assert preferences.language == "pl"
    assert preferences.title_template == DEFAULT_TITLE_TEMPLATE
    assert preferences.output_format == "kepub"
    assert preferences.direction == "rtl"
    assert preferences.verify is False
    assert preferences.open_output_after is False
    assert warning is None


def test_valid_preferences_round_trip_through_json(tmp_path: Path) -> None:
    path = tmp_path / "nested" / "settings.json"
    original = Preferences(
        theme="light",
        ui_language="pl",
        output_format="cbz",
        direction="ltr",
        language="ja",
        title_template="{series} #{volume}",
        last_output_directory=r"D:\Komi\Żółć",
        verify=True,
        open_output_after=True,
    )

    save_preferences(original, path)
    loaded, warning = load_preferences(path)

    assert loaded == original
    assert warning is None
    data = json.loads(path.read_text(encoding="utf-8"))
    assert set(data) == {
        "theme",
        "ui_language",
        "output_format",
        "direction",
        "language",
        "title_template",
        "last_output_directory",
        "verify",
        "open_output_after",
    }
    assert "series" not in data and "author" not in data and "queue" not in data
    assert [entry.name for entry in path.parent.iterdir()] == ["settings.json"]


@pytest.mark.parametrize("content", ["{not json", "[]", '"text"', "null", ""])
def test_corrupt_or_non_object_settings_restore_defaults(
    tmp_path: Path, content: str
) -> None:
    path = tmp_path / "settings.json"
    path.write_text(content, encoding="utf-8")

    preferences, warning = load_preferences(path)

    assert preferences == Preferences()
    assert warning is not None
    assert "settings" in warning.lower()


def test_invalid_fields_are_reset_individually_and_valid_fields_are_kept(
    tmp_path: Path,
) -> None:
    path = tmp_path / "settings.json"
    path.write_text(
        json.dumps(
            {
                "theme": "light",
                "ui_language": "de",
                "output_format": "cbz",
                "direction": "sideways",
                "language": "not a valid tag",
                "title_template": "{publisher}",
                "last_output_directory": "C:/Books",
                "verify": "yes",
                "open_output_after": True,
                "unknown_future_setting": "ignored",
            }
        ),
        encoding="utf-8",
    )

    preferences, warning = load_preferences(path)

    assert preferences.theme == "light"
    assert preferences.ui_language == "en"
    assert preferences.output_format == "cbz"
    assert preferences.last_output_directory == "C:/Books"
    assert preferences.open_output_after is True
    assert preferences.direction == "rtl"
    assert preferences.language == "pl"
    assert preferences.title_template == DEFAULT_TITLE_TEMPLATE
    assert preferences.verify is False
    assert warning is not None
    assert "invalid" in warning.lower()


def test_corrupt_json_does_not_modify_other_files(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    path.write_text("{broken", encoding="utf-8")
    unrelated = tmp_path / "unrelated.txt"
    unrelated.write_text("keep me", encoding="utf-8")

    load_preferences(path)

    assert path.read_text(encoding="utf-8") == "{broken"
    assert unrelated.read_text(encoding="utf-8") == "keep me"


def test_save_failure_cleans_up_its_temporary_file(tmp_path: Path, monkeypatch) -> None:
    path = tmp_path / "settings.json"
    original = Preferences(theme="light")
    save_preferences(original, path)

    def fail_replace(source, destination) -> None:
        raise OSError("simulated replace failure")

    monkeypatch.setattr(settings.os, "replace", fail_replace)
    with pytest.raises(OSError, match="simulated replace failure"):
        save_preferences(Preferences(theme="system"), path)

    assert load_preferences(path)[0] == original
    assert [entry.name for entry in tmp_path.iterdir()] == ["settings.json"]


def test_windows_default_path_uses_local_app_data(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(settings.sys, "platform", "win32")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))

    assert settings.default_settings_path() == tmp_path / "Komi" / "settings.json"
