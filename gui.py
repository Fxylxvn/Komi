"""pywebview desktop interface and GUI-facing controller for Komi."""

from __future__ import annotations

import base64
import logging
import os
import re
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from io import BytesIO
from pathlib import Path
from typing import Any

from PIL import Image, ImageOps

from core.converter import (
    OUTPUT_SUFFIXES,
    ConversionCancelled,
    ConversionOptions,
    OutputFormat,
    PageSelection,
    ProgressEvent,
    ProgressStage,
    ReadingDirection,
    ResultStatus,
    convert,
)
from core.errors import KomiError
from core.i18n import (
    DEFAULT_UI_LANGUAGE,
    SUPPORTED_UI_LANGUAGES,
    catalog,
    normalize_language,
    translate,
    translate_plural,
)
from core.metadata import (
    InvalidMetadataError,
    InvalidTitleTemplateError,
    filename_for_title,
    generate_title,
    validate_metadata_values,
    validate_text,
    validate_title_template,
)
from core.processing import (
    ProcessingError,
    ProcessingSettings,
    apply_processing,
    output_format_for,
)
from core.scanner import (
    ImageInfo,
    ScanError,
    contains_supported_images,
    discover_volume_directories,
    has_direct_images,
    natural_sort_key,
    scan_volume,
)
from core.settings import (
    DIRECTIONS,
    OUTPUT_FORMATS,
    THEMES,
    Preferences,
    default_settings_path,
    load_preferences,
    save_preferences,
)

logger = logging.getLogger("komi.gui")

UI_INDEX = Path(__file__).resolve().parent / "ui" / "index.html"
THUMBNAIL_BOUNDS = (160, 224)
EDITOR_THUMBNAIL_BOUNDS = (112, 160)
THUMBNAIL_BACKGROUND = (34, 36, 40)
PREVIEW_MAX_EDGE = 1600
PROGRESS_INTERVAL_SECONDS = 0.075
MAX_NOTICE_LENGTH = 700

_SETTINGS_FIELDS = frozenset(
    {
        "series",
        "author",
        "language",
        "start_volume",
        "title_template",
        "direction",
        "output_format",
        "output_directory",
        "theme",
        "ui_language",
        "verify",
        "open_output_after",
    }
)
_JOB_INDEPENDENT_FIELDS = frozenset(
    {"theme", "ui_language", "verify", "open_output_after"}
)
_CHOICES = {
    "direction": DIRECTIONS,
    "output_format": OUTPUT_FORMATS,
    "theme": THEMES,
    "ui_language": SUPPORTED_UI_LANGUAGES,
}
_IMPORT_MODES = frozenset({"volumes", "series", "auto"})
_STAGE_STATUS = {
    ProgressStage.STARTING: "converting",
    ProgressStage.CONVERTING: "converting",
    ProgressStage.VERIFYING: "verifying",
    ProgressStage.COMPLETED: "completed",
    ProgressStage.SKIPPED: "skipped",
    ProgressStage.FAILED: "failed",
    ProgressStage.CANCELLED: "cancelled",
}


@dataclass
class QueueEntry:
    """One imported volume kept in the in-memory queue."""

    id: str
    directory: Path
    images: tuple[ImageInfo, ...]
    thumbnail: str | None
    number_override: int | None = None

    @property
    def pages(self) -> int:
        return len(self.images)

    @property
    def input_bytes(self) -> int:
        return sum(image.byte_size for image in self.images)


@dataclass
class VolumeEdit:
    """Saved in-memory page and processing choices for one volume."""

    page_order: list[int]
    excluded: set[int] = field(default_factory=set)
    cover: int | None = None
    processing: ProcessingSettings = field(default_factory=ProcessingSettings)

    def included_order(self) -> tuple[int, ...]:
        return tuple(index for index in self.page_order if index not in self.excluded)

    def effective_cover(self) -> int | None:
        included = self.included_order()
        if not included:
            return None
        return self.cover if self.cover is not None else included[0]

    def has_page_edits(self) -> bool:
        return (
            bool(self.excluded)
            or self.cover is not None
            or self.page_order != list(range(len(self.page_order)))
        )


@dataclass
class EntryState:
    """Conversion status for a queue entry."""

    status: str = "pending"
    message: str = ""


@dataclass(frozen=True)
class _Analysis:
    validation: dict[str, Any]
    titles: dict[str, str | None]
    filenames: dict[str, str | None]


@dataclass(frozen=True)
class _ImportUnit:
    directory: Path
    series_parent_name: str | None


@dataclass(frozen=True)
class _ConversionItem:
    id: str
    directory: Path
    number: int
    title: str
    destination: Path
    page_selection: PageSelection


@dataclass(frozen=True)
class _ConversionJob:
    items: tuple[_ConversionItem, ...]
    series: str
    author: str
    language: str
    title_template: str
    output_format: OutputFormat
    direction: ReadingDirection
    output_directory: Path
    verify: bool
    overwrite: bool
    open_output_after: bool


class KomiController:
    """Thread-safe application state and background work, independent of the window."""

    def __init__(
        self,
        preferences_path: Path | None = None,
        *,
        open_folder: Callable[[Path], None] | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self._settings_path = (
            Path(preferences_path)
            if preferences_path is not None
            else default_settings_path()
        )
        self._preferences, warning = load_preferences(self._settings_path)
        self._series = ""
        self._author = ""
        self._language = self._preferences.language
        self._start_volume = 1
        self._title_template = self._preferences.title_template
        self._direction = self._preferences.direction
        self._output_format = self._preferences.output_format
        self._output_directory = self._preferences.last_output_directory
        self._theme = self._preferences.theme
        self._ui_language = normalize_language(self._preferences.ui_language)
        self._verify = self._preferences.verify
        self._open_output_after = self._preferences.open_output_after

        self._queue: list[QueueEntry] = []
        self._edits: dict[str, VolumeEdit] = {}
        self._statuses: dict[str, EntryState] = {}
        self._next_entry_id = 1
        self._report: dict[str, Any] | None = None
        self._events: list[dict[str, Any]] = []
        self._next_event_id = 1
        self._state_version = 1

        self._importing = False
        self._converting = False
        self._pending_import: dict[str, Any] | None = None
        self._import_cancel: threading.Event | None = None
        self._cancel_event: threading.Event | None = None
        self._import_thread: threading.Thread | None = None
        self._convert_thread: threading.Thread | None = None
        self._open_folder = open_folder or _open_folder_default

        if warning is not None:
            self._notice_locked("warning", self._startup_warning(warning))

    # Public state and event queries

    def get_state(self) -> dict[str, Any]:
        with self._lock:
            return self._snapshot_locked()

    def poll_events(self, cursor: int = 0, state_version: int = 0) -> dict[str, Any]:
        """Return events after cursor and a fresh state when its version changed."""
        with self._lock:
            cursor = self._non_negative_int(cursor)
            state_version = self._non_negative_int(state_version)
            cursor = min(cursor, len(self._events))
            events = [dict(event) for event in self._events[cursor:]]
            state = (
                self._snapshot_locked()
                if state_version != self._state_version
                else None
            )
            return {"cursor": len(self._events), "events": events, "state": state}

    def wait_for_idle(self, timeout: float = 10.0) -> bool:
        """Wait for imports/conversion; useful for tests and orderly shutdown."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if not self.is_busy():
                return True
            time.sleep(0.01)
        return not self.is_busy()

    def is_busy(self) -> bool:
        with self._lock:
            return self._importing or self._converting

    # Queue and settings mutation

    def update_settings(self, patch: dict[str, Any]) -> dict[str, Any]:
        """Validate and apply a whitelisted settings patch, persisting preferences."""
        if not isinstance(patch, dict):
            return self._with_notice("error", self._t("notice.settings_fields"))
        with self._lock:
            if not patch:
                return self._snapshot_locked()
            if any(not isinstance(key, str) for key in patch):
                self._notice_locked("error", self._t("notice.setting_unsupported"))
                return self._snapshot_locked()
            unknown = set(patch) - _SETTINGS_FIELDS
            if unknown:
                self._notice_locked("error", self._t("notice.setting_unsupported"))
                return self._snapshot_locked()
            busy = self._importing or self._converting
            if busy and any(key not in _JOB_INDEPENDENT_FIELDS for key in patch):
                self._notice_locked("warning", self._t("notice.settings_locked"))
                return self._snapshot_locked()

            normalized: dict[str, Any] = {}
            for key, value in patch.items():
                problem, clean_value = _validate_setting_value(
                    key, value, self._ui_language
                )
                if problem is not None:
                    self._notice_locked("error", problem)
                    return self._snapshot_locked()
                normalized[key] = clean_value

            changed = False
            for key, value in normalized.items():
                if getattr(self, f"_{key}") == value:
                    continue
                setattr(self, f"_{key}", value)
                changed = True
            if changed:
                if any(key not in _JOB_INDEPENDENT_FIELDS for key in normalized):
                    self._reset_conversion_results_locked()
                self._persist_preferences_locked()
                self._touch_locked()
            return self._snapshot_locked()

    def reorder_queue(self, ids: list[str]) -> dict[str, Any]:
        with self._lock:
            if self._reject_queue_change_locked():
                return self._snapshot_locked()
            current_ids = [entry.id for entry in self._queue]
            if (
                not isinstance(ids, list)
                or not all(isinstance(entry_id, str) for entry_id in ids)
                or len(ids) != len(current_ids)
                or len(set(ids)) != len(ids)
                or set(ids) != set(current_ids)
            ):
                self._notice_locked("error", self._t("notice.order_invalid"))
                return self._snapshot_locked()
            if ids == current_ids:
                return self._snapshot_locked()
            by_id = {entry.id: entry for entry in self._queue}
            self._queue = [by_id[entry_id] for entry_id in ids]
            self._reset_conversion_results_locked()
            self._touch_locked()
            return self._snapshot_locked()

    def remove_volume(self, entry_id: str) -> dict[str, Any]:
        with self._lock:
            if self._reject_queue_change_locked():
                return self._snapshot_locked()
            if not isinstance(entry_id, str):
                self._notice_locked("error", self._t("notice.volume_missing"))
                return self._snapshot_locked()
            remaining = [entry for entry in self._queue if entry.id != entry_id]
            if len(remaining) == len(self._queue):
                self._notice_locked("error", self._t("notice.volume_missing"))
                return self._snapshot_locked()
            self._queue = remaining
            self._statuses.pop(entry_id, None)
            self._edits.pop(entry_id, None)
            self._reset_conversion_results_locked()
            self._touch_locked()
            return self._snapshot_locked()

    def clear_queue(self) -> dict[str, Any]:
        with self._lock:
            if self._reject_queue_change_locked():
                return self._snapshot_locked()
            if not self._queue:
                return self._snapshot_locked()
            self._queue = []
            self._edits = {}
            self._statuses = {}
            self._report = None
            self._touch_locked()
            return self._snapshot_locked()

    def set_volume_number(self, entry_id: str, value: Any) -> dict[str, Any]:
        with self._lock:
            if self._reject_queue_change_locked():
                return self._snapshot_locked()
            entry = self._find_entry_locked(entry_id)
            number = _as_positive_int(value)
            if entry is None:
                self._notice_locked("error", self._t("notice.volume_missing"))
                return self._snapshot_locked()
            if number is None:
                self._notice_locked("error", self._t("notice.volume_number_positive"))
                return self._snapshot_locked()
            if entry.number_override != number:
                entry.number_override = number
                self._reset_conversion_results_locked()
                self._touch_locked()
            return self._snapshot_locked()

    def reset_volume_numbers(self) -> dict[str, Any]:
        with self._lock:
            if self._reject_queue_change_locked():
                return self._snapshot_locked()
            if not any(entry.number_override is not None for entry in self._queue):
                return self._snapshot_locked()
            for entry in self._queue:
                entry.number_override = None
            self._reset_conversion_results_locked()
            self._touch_locked()
            return self._snapshot_locked()

    # Volume editor and processing preferences

    def get_volume_editor(self, entry_id: str) -> dict[str, Any]:
        with self._lock:
            if self._importing or self._converting:
                return {"ok": False, "error": self._t("editor.error.busy")}
            entry = self._find_entry_locked(entry_id)
            if entry is None:
                return {"ok": False, "error": self._t("editor.error.volume_missing")}
            edit = self._edit_locked(entry)
            analysis = self._analyse_locked()
            return {
                "ok": True,
                "editor": {
                    "volume_id": entry.id,
                    "title": analysis.titles.get(entry.id),
                    "folder_name": entry.directory.name,
                    "pages": [
                        {
                            "index": index,
                            "name": image.source.name,
                            "width": image.width,
                            "height": image.height,
                            "byte_size": image.byte_size,
                            "chapter": image.chapter,
                            "format": image.format,
                        }
                        for index, image in enumerate(entry.images)
                    ],
                    "page_order": list(edit.page_order),
                    "excluded": sorted(edit.excluded),
                    "cover": edit.cover,
                    "effective_cover": edit.effective_cover(),
                    "processing": edit.processing.to_dict(),
                    "defaults": ProcessingSettings().to_dict(),
                    "output_format": self._output_format,
                    "is_kepub": self._output_format == "kepub",
                },
            }

    def get_editor_thumbnail(self, entry_id: str, page_index: Any) -> dict[str, Any]:
        with self._lock:
            entry = self._find_entry_locked(entry_id)
            image, error = self._editor_page_locked(entry, page_index)
        if error is not None or image is None:
            return {"ok": False, "error": error or self._t("editor.error.page_missing")}
        thumbnail = _make_thumbnail(image.source, bounds=EDITOR_THUMBNAIL_BOUNDS)
        if thumbnail is None:
            return {"ok": False, "error": self._t("editor.error.thumbnail_failed")}
        return {"ok": True, "thumbnail": thumbnail}

    def preview_processing(
        self, entry_id: str, page_index: Any, settings_payload: Any
    ) -> dict[str, Any]:
        """Process only one selected page for an editor preview, never for export."""
        with self._lock:
            entry = self._find_entry_locked(entry_id)
            image, error = self._editor_page_locked(entry, page_index)
            language = self._ui_language
        if error is not None or image is None:
            return {"ok": False, "error": error or self._t("editor.error.page_missing")}
        try:
            settings = ProcessingSettings.from_dict(settings_payload)
        except ProcessingError as exc:
            return {"ok": False, "error": exc.localized(language)}
        try:
            with Image.open(image.source) as opened:
                opened.load()
                original = opened.copy()
                processed = apply_processing(opened, settings)
            try:
                return {
                    "ok": True,
                    "processing_enabled": settings.enabled,
                    "original": _preview_payload(original),
                    "processed": _preview_payload(processed),
                }
            finally:
                original.close()
                processed.close()
        except Exception as exc:
            logger.exception("Preview processing failed for %s", image.source)
            return {
                "ok": False,
                "error": self._t(
                    "editor.error.preview_failed",
                    message=_friendly_exception(exc, language),
                ),
            }

    def apply_volume_editor(self, entry_id: str, payload: Any) -> dict[str, Any]:
        with self._lock:
            if self._importing or self._converting:
                return {"ok": False, "error": self._t("editor.error.busy")}
            entry = self._find_entry_locked(entry_id)
            if entry is None:
                return {"ok": False, "error": self._t("editor.error.volume_missing")}
            edit, error = self._parse_editor_payload_locked(entry, payload)
            if error is not None or edit is None:
                return {
                    "ok": False,
                    "error": error or self._t("editor.error.invalid_payload"),
                }
            previous_cover = self._edit_locked(entry).effective_cover()
            self._edits[entry.id] = edit
            if edit.effective_cover() != previous_cover:
                cover_index = edit.effective_cover()
                if cover_index is not None:
                    thumbnail = _make_thumbnail(entry.images[cover_index].source)
                    if thumbnail is not None:
                        entry.thumbnail = thumbnail
            self._reset_conversion_results_locked()
            self._touch_locked()
            self._notice_locked("success", self._t("editor.notice.applied"))
            return {"ok": True, "state": self._snapshot_locked()}

    def copy_processing_settings(
        self, source_id: str, target_ids: list[str] | None = None
    ) -> dict[str, Any]:
        with self._lock:
            if self._reject_queue_change_locked():
                return self._snapshot_locked()
            source = self._find_entry_locked(source_id)
            if source is None:
                self._notice_locked("error", self._t("copy.error.volume_missing"))
                return self._snapshot_locked()
            others = [entry for entry in self._queue if entry.id != source.id]
            if target_ids is None:
                targets = others
            elif isinstance(target_ids, list) and all(
                isinstance(target, str) for target in target_ids
            ):
                unique_targets = list(dict.fromkeys(target_ids))
                by_id = {entry.id: entry for entry in others}
                if any(target not in by_id for target in unique_targets):
                    self._notice_locked("error", self._t("copy.error.invalid_targets"))
                    return self._snapshot_locked()
                targets = [by_id[target] for target in unique_targets]
            else:
                self._notice_locked("error", self._t("copy.error.invalid_targets"))
                return self._snapshot_locked()
            if not targets:
                self._notice_locked("info", self._t("copy.notice.no_targets"))
                return self._snapshot_locked()
            settings = self._edit_locked(source).processing
            for target in targets:
                self._edit_locked(target).processing = settings
            self._reset_conversion_results_locked()
            self._touch_locked()
            self._notice_locked(
                "success",
                self._t("copy.notice.copied", count=len(targets)),
            )
            return self._snapshot_locked()

    def _parse_editor_payload_locked(
        self, entry: QueueEntry, payload: Any
    ) -> tuple[VolumeEdit | None, str | None]:
        if not isinstance(payload, dict):
            return None, self._t("editor.error.invalid_payload")
        page_count = len(entry.images)
        order = payload.get("page_order")
        if (
            not isinstance(order, list)
            or len(order) != page_count
            or any(type(index) is not int for index in order)
            or sorted(order) != list(range(page_count))
        ):
            return None, self._t("editor.error.invalid_order")
        excluded = payload.get("excluded", [])
        if (
            not isinstance(excluded, list)
            or any(type(index) is not int for index in excluded)
            or len(set(excluded)) != len(excluded)
            or any(not 0 <= index < page_count for index in excluded)
        ):
            return None, self._t("editor.error.invalid_excluded")
        excluded_set = set(excluded)
        included = [index for index in order if index not in excluded_set]
        if not included:
            return None, self._t("editor.error.no_pages_included")
        cover = payload.get("cover")
        if cover is not None and (type(cover) is not int or cover not in included):
            return None, self._t("editor.error.cover_not_included")
        try:
            processing = ProcessingSettings.from_dict(payload.get("processing", {}))
        except ProcessingError as exc:
            return None, exc.localized(self._ui_language)
        return (
            VolumeEdit(
                page_order=list(order),
                excluded=excluded_set,
                cover=cover,
                processing=processing,
            ),
            None,
        )

    def _editor_page_locked(
        self, entry: QueueEntry | None, page_index: Any
    ) -> tuple[ImageInfo | None, str | None]:
        if entry is None:
            return None, self._t("editor.error.volume_missing")
        if type(page_index) is not int or not 0 <= page_index < len(entry.images):
            return None, self._t("editor.error.page_missing")
        return entry.images[page_index], None

    # Imports

    def start_import(
        self, raw_paths: Sequence[str] | str, mode: str = "volumes"
    ) -> dict[str, Any]:
        """Start an import, pausing auto-drops whose structure is ambiguous."""
        if mode not in _IMPORT_MODES:
            return self._with_notice("error", self._t("notice.import_mode_unsupported"))
        if isinstance(raw_paths, str):
            raw_paths = [raw_paths]
        if not isinstance(raw_paths, (list, tuple)) or any(
            not isinstance(raw, str) or not raw or len(raw) > 4096 for raw in raw_paths
        ):
            return self._with_notice("error", self._t("notice.import_bad_paths"))
        with self._lock:
            if self._pending_import is not None:
                self._notice_locked("warning", self._t("notice.import_choice_pending"))
                return self._snapshot_locked()
            if self._importing or self._converting:
                self._notice_locked("warning", self._t("notice.busy"))
                return self._snapshot_locked()
            if not raw_paths:
                return self._snapshot_locked()
            if mode == "auto" and self._ambiguous_drop_paths(raw_paths):
                names = [_short_path(raw) for raw in raw_paths]
                full_paths = [str(Path(raw).expanduser()) for raw in raw_paths]
                self._pending_import = {"paths": list(raw_paths)}
                self._touch_locked()
                self._next_event_locked(
                    "import_choice_required",
                    {"paths": names, "full_paths": full_paths},
                )
                return self._snapshot_locked()
            return self._start_import_locked(list(raw_paths), mode)

    def resolve_import_choice(self, choice: Any) -> dict[str, Any]:
        """Resolve an ambiguous drop as chapters of one volume or separate volumes."""
        with self._lock:
            pending = self._pending_import
            if pending is None:
                self._notice_locked("warning", self._t("notice.import_choice_expired"))
                return self._snapshot_locked()
            if choice not in ("chapters", "separate", "cancel"):
                self._notice_locked("error", self._t("notice.import_choice_invalid"))
                return self._snapshot_locked()
            raw_paths = list(pending["paths"])
            self._pending_import = None
            self._touch_locked()
            if choice == "cancel":
                self._notice_locked("info", self._t("notice.import_cancelled"))
                return self._snapshot_locked()
            if self._importing or self._converting:
                self._notice_locked("warning", self._t("notice.busy"))
                return self._snapshot_locked()
            mode = "volumes" if choice == "chapters" else "auto"
            return self._start_import_locked(raw_paths, mode)

    def _ambiguous_drop_paths(self, raw_paths: Sequence[str]) -> list[Path]:
        ambiguous: list[Path] = []
        for raw in raw_paths:
            try:
                path = Path(raw).expanduser().resolve(strict=True)
            except (OSError, RuntimeError):
                continue
            if (
                path.is_dir()
                and not has_direct_images(path)
                and contains_supported_images(path)
            ):
                ambiguous.append(path)
        return ambiguous

    def _pending_import_choice_payload_locked(self) -> dict[str, Any] | None:
        if self._pending_import is None:
            return None
        raw_paths = list(self._pending_import["paths"])
        return {
            "paths": [_short_path(raw) for raw in raw_paths],
            "full_paths": [str(Path(raw).expanduser()) for raw in raw_paths],
        }

    def _start_import_locked(self, raw_paths: list[str], mode: str) -> dict[str, Any]:
        self._pending_import = None
        self._importing = True
        self._import_cancel = threading.Event()
        self._touch_locked()
        self._next_event_locked("import_started", {"mode": mode})
        state = self._snapshot_locked()
        thread = threading.Thread(
            target=self._import_worker,
            args=(raw_paths, mode, self._import_cancel),
            name="komi-import",
            daemon=True,
        )
        self._import_thread = thread
        thread.start()
        return state

    def _import_worker(
        self,
        raw_paths: list[str],
        mode: str,
        cancel_event: threading.Event,
    ) -> None:
        added = 0
        processed = 0
        try:
            ordered = sorted(
                dict.fromkeys(raw_paths),
                key=lambda raw: (natural_sort_key(Path(raw).name), raw.casefold(), raw),
            )
            resolved_paths: list[Path] = []
            for raw in ordered:
                if cancel_event.is_set():
                    break
                try:
                    path = Path(raw).expanduser().resolve(strict=True)
                except (OSError, RuntimeError):
                    self._notice(
                        "warning",
                        self._t("notice.import_unreadable", name=_short_path(raw)),
                    )
                    continue
                if not path.is_dir():
                    self._notice(
                        "warning",
                        self._t(
                            "notice.import_not_folder",
                            name=path.name or _short_path(raw),
                        ),
                    )
                    continue
                resolved_paths.append(path)

            with self._lock:
                exclude, _error = _resolve_output_directory(
                    self._output_directory, self._ui_language
                )

            units: list[_ImportUnit] = []
            for path in resolved_paths:
                if cancel_event.is_set():
                    break
                has_images = has_direct_images(path)
                if mode == "volumes":
                    # Explicit Add folder intent: every selected directory is
                    # one volume, whether flat or organized into chapters.
                    units.append(_ImportUnit(path, None))
                    continue
                if mode == "series" and has_images:
                    self._notice(
                        "info",
                        self._t("notice.single_volume_use_add", name=path.name),
                    )
                    continue
                if has_images:
                    units.append(_ImportUnit(path, None))
                    continue

                # Import series and auto mode: immediate subfolders are volumes.
                try:
                    children = discover_volume_directories(path, exclude=exclude)
                except ScanError as exc:
                    self._notice(
                        "warning",
                        self._t(
                            "notice.import_failed_path",
                            name=path.name,
                            message=self._localize_exception(exc),
                        ),
                    )
                    continue
                for child in children:
                    units.append(_ImportUnit(child, path.name or None))

            with self._lock:
                existing_keys = {_path_key(entry.directory) for entry in self._queue}
            already_in_queue = 0
            selected_keys: set[str] = set()
            unique_units: list[_ImportUnit] = []
            for unit in units:
                key = _path_key(unit.directory)
                if key in existing_keys:
                    already_in_queue += 1
                    continue
                if key in selected_keys:
                    continue
                selected_keys.add(key)
                unique_units.append(unit)
            if already_in_queue:
                self._notice(
                    "info",
                    self._tp("notice.already_in_queue", already_in_queue),
                )

            total = len(unique_units)
            if total:
                self._emit_import_progress(0, total, "", 0)
            for unit in unique_units:
                if cancel_event.is_set():
                    break
                name = unit.directory.name
                try:
                    volume = scan_volume(unit.directory)
                    if cancel_event.is_set():
                        break
                    thumbnail = _make_thumbnail(volume.images[0].source)
                    with self._lock:
                        entry = QueueEntry(
                            id=f"volume-{self._next_entry_id}",
                            directory=unit.directory,
                            images=volume.images,
                            thumbnail=thumbnail,
                        )
                        self._next_entry_id += 1
                        self._queue.append(entry)
                        self._edits[entry.id] = VolumeEdit(
                            page_order=list(range(len(volume.images)))
                        )
                        self._statuses[entry.id] = EntryState()
                        self._reset_conversion_results_locked()
                        added += 1
                        if unit.series_parent_name and not self._series.strip():
                            self._series = unit.series_parent_name
                    # A newly added volume is always left in automatic numbering mode.
                except Exception as exc:
                    logger.info("Import skipped %s: %s", unit.directory, exc)
                    self._notice(
                        "warning",
                        self._t(
                            "notice.import_failed_path",
                            name=name,
                            message=_friendly_exception(exc, self._ui_language),
                        ),
                    )
                processed += 1
                self._emit_import_progress(processed, total, name, added)

            if added and not cancel_event.is_set():
                self._notice(
                    "success",
                    self._tp("notice.imported", added),
                )
            elif cancel_event.is_set():
                self._notice("info", self._t("notice.import_cancelled"))
        except Exception as exc:  # defensive: never lose the worker silently
            logger.exception("Unexpected import failure")
            self._notice(
                "error",
                self._t(
                    "notice.import_unexpected",
                    type=type(exc).__name__,
                    message=str(exc),
                ),
            )
        finally:
            with self._lock:
                self._importing = False
                self._import_cancel = None
                self._import_thread = None
                self._touch_locked()

    def _emit_import_progress(
        self, processed: int, total: int, current: str, added: int
    ) -> None:
        with self._lock:
            self._next_event_locked(
                "import_progress",
                {
                    "processed": processed,
                    "total": total,
                    "current": current,
                    "added": added,
                },
            )

    # Conversion

    def start_conversion(self, conflict_mode: str | None = None) -> dict[str, Any]:
        """Start conversion when validation passes and conflicts were explicitly resolved."""
        if conflict_mode not in (None, "skip_existing", "replace_existing"):
            return self._with_notice(
                "error", self._t("notice.invalid_overwrite_choice")
            )
        with self._lock:
            if self._pending_import is not None:
                self._notice_locked("warning", self._t("notice.import_choice_pending"))
                return self._snapshot_locked()
            if self._importing or self._converting:
                self._notice_locked("warning", self._t("notice.busy"))
                return self._snapshot_locked()
            analysis = self._analyse_locked()
            validation = analysis.validation
            if not validation["can_convert"]:
                reason = (
                    validation["blocking"][0]
                    if validation["blocking"]
                    else self._t("validation.conversion_cannot_start")
                )
                self._notice_locked("warning", reason)
                return self._snapshot_locked()
            existing = validation["existing_outputs"]
            if existing and conflict_mode not in ("skip_existing", "replace_existing"):
                self._notice_locked(
                    "warning",
                    self._t("notice.existing_outputs_choice"),
                )
                return self._snapshot_locked()
            overwrite = conflict_mode == "replace_existing"
            try:
                series, author, language = validate_metadata_values(
                    self._series, self._author, self._language
                )
                validate_title_template(self._title_template)
                output_format = OutputFormat(self._output_format)
                direction = ReadingDirection(self._direction)
                output_directory, output_problem = _resolve_output_directory(
                    self._output_directory, self._ui_language
                )
            except (KomiError, ValueError) as exc:
                self._notice_locked(
                    "warning", _friendly_exception(exc, self._ui_language)
                )
                return self._snapshot_locked()
            if output_directory is None:
                self._notice_locked(
                    "warning", output_problem or self._t("validation.output_choose")
                )
                return self._snapshot_locked()

            items: list[_ConversionItem] = []
            for index, entry in enumerate(self._queue):
                title = analysis.titles.get(entry.id)
                filename = analysis.filenames.get(entry.id)
                number = self._effective_number_locked(entry, index)
                edit = self._edit_locked(entry)
                included_order = edit.included_order()
                if title is None or filename is None:
                    self._notice_locked("warning", self._t("notice.resolve_settings"))
                    return self._snapshot_locked()
                if not included_order:
                    self._notice_locked(
                        "warning", self._t("editor.error.no_pages_included")
                    )
                    return self._snapshot_locked()
                items.append(
                    _ConversionItem(
                        id=entry.id,
                        directory=entry.directory,
                        number=number,
                        title=title,
                        destination=output_directory / filename,
                        page_selection=PageSelection(
                            order=included_order,
                            cover=edit.cover,
                            processing=edit.processing,
                        ),
                    )
                )
            job = _ConversionJob(
                items=tuple(items),
                series=series,
                author=author,
                language=language,
                title_template=self._title_template,
                output_format=output_format,
                direction=direction,
                output_directory=output_directory,
                verify=self._verify,
                overwrite=overwrite,
                open_output_after=self._open_output_after,
            )
            self._statuses = {entry.id: EntryState() for entry in self._queue}
            self._report = None
            self._converting = True
            self._cancel_event = threading.Event()
            self._touch_locked()
            state = self._snapshot_locked()
            thread = threading.Thread(
                target=self._conversion_worker,
                args=(job, self._cancel_event),
                name="komi-conversion",
                daemon=True,
            )
            self._convert_thread = thread
        thread.start()
        return state

    def _conversion_worker(
        self, job: _ConversionJob, cancel_event: threading.Event
    ) -> None:
        started = time.perf_counter()
        unexpected: Exception | None = None
        converted_output_bytes = 0
        try:
            for position, item in enumerate(job.items):
                if cancel_event.is_set():
                    self._mark_cancelled(position, job)
                    break
                with self._lock:
                    state = self._statuses[item.id]
                    state.status = "converting"
                    state.message = ""
                options = ConversionOptions(
                    source=item.directory,
                    series=job.series,
                    author=job.author,
                    language=job.language,
                    start_volume=item.number,
                    title_template=job.title_template,
                    direction=job.direction,
                    output_format=job.output_format,
                    verify=job.verify,
                    overwrite=job.overwrite,
                    batch=False,
                    output=job.output_directory,
                    page_selection=item.page_selection,
                )
                gate: dict[str, Any] = {"stage": None, "time": 0.0}

                def on_progress(
                    event: ProgressEvent,
                    *,
                    _position: int = position,
                    _item: _ConversionItem = item,
                    _gate: dict[str, Any] = gate,
                ) -> None:
                    self._on_engine_progress(
                        job,
                        _item,
                        _position,
                        len(job.items),
                        event,
                        cancel_event,
                        _gate,
                    )

                try:
                    report = convert(options, progress=on_progress, cancel=cancel_event)
                except ConversionCancelled:
                    with self._lock:
                        self._statuses[item.id] = EntryState("cancelled")
                    self._mark_cancelled(position + 1, job)
                    break
                except Exception as exc:
                    logger.exception(
                        "Unexpected conversion error for %s", item.directory
                    )
                    with self._lock:
                        state = self._statuses[item.id]
                        state.status = "failed"
                        state.message = _friendly_exception(exc, self._ui_language)
                    continue

                result = report.results[0]
                with self._lock:
                    state = self._statuses[item.id]
                    state.status = (
                        "completed"
                        if result.status is ResultStatus.CONVERTED
                        else result.status.value
                    )
                    state.message = self._result_message(result)
                if result.status is ResultStatus.CONVERTED:
                    converted_output_bytes += result.output_bytes
        except Exception as exc:
            unexpected = exc
            logger.exception("Conversion worker stopped unexpectedly")
            with self._lock:
                self._notice_locked(
                    "error",
                    self._t(
                        "notice.conversion_unexpected",
                        type=type(exc).__name__,
                        message=str(exc),
                    ),
                )
                for item in job.items:
                    state = self._statuses.get(item.id)
                    if state is not None and state.status in (
                        "pending",
                        "converting",
                        "verifying",
                    ):
                        state.status = "failed"
                        state.message = self._t("notice.conversion_stopped_item")
        finally:
            with self._lock:
                statuses = [
                    self._statuses.get(item.id, EntryState()).status
                    for item in job.items
                ]
                converted = statuses.count("completed")
                failed = statuses.count("failed")
                skipped = statuses.count("skipped")
                cancelled = statuses.count("cancelled")
                if cancelled:
                    outcome = "cancelled"
                elif unexpected is not None:
                    outcome = "error"
                else:
                    outcome = "completed"
                self._report = {
                    "outcome": outcome,
                    "converted": converted,
                    "failed": failed,
                    "skipped": skipped,
                    "cancelled": cancelled,
                    "total_seconds": round(time.perf_counter() - started, 3),
                    "total_output_bytes": converted_output_bytes,
                    "output_directory": str(job.output_directory),
                }
                self._converting = False
                self._cancel_event = None
                self._convert_thread = None
                self._touch_locked()
                should_open = (
                    job.open_output_after and converted > 0 and outcome != "cancelled"
                )
            if should_open:
                self._open_folder_safely(job.output_directory)

    def _on_engine_progress(
        self,
        job: _ConversionJob,
        item: _ConversionItem,
        position: int,
        total: int,
        event: ProgressEvent,
        cancel_event: threading.Event,
        gate: dict[str, Any],
    ) -> None:
        now = time.perf_counter()
        stage_changed = gate["stage"] is not event.stage
        boundary = event.current_page in (0, event.total_pages)
        if (
            not stage_changed
            and not boundary
            and now - gate["time"] < PROGRESS_INTERVAL_SECONDS
        ):
            return
        gate["stage"] = event.stage
        gate["time"] = now
        with self._lock:
            state = self._statuses.get(item.id)
            if state is not None:
                state.status = _STAGE_STATUS.get(event.stage, "converting")
            volume_fraction = _volume_fraction(event, job.verify)
            overall = min(1.0, max(0.0, (position + volume_fraction) / total))
            self._next_event_locked(
                "progress",
                {
                    "volume_id": item.id,
                    "volume_index": position + 1,
                    "volume_total": total,
                    "title": item.title,
                    "stage": event.stage.value,
                    "current_page": event.current_page,
                    "total_pages": event.total_pages,
                    "volume_fraction": round(volume_fraction, 4),
                    "overall_fraction": round(overall, 5),
                    "overall_percent": round(overall * 100),
                    "cancelling": cancel_event.is_set(),
                },
            )

    def _mark_cancelled(self, start_position: int, job: _ConversionJob) -> None:
        with self._lock:
            for item in job.items[start_position:]:
                self._statuses[item.id] = EntryState("cancelled")

    def cancel_conversion(self) -> dict[str, Any]:
        """Request cooperative cancellation at the next safe page boundary."""
        with self._lock:
            if self._converting and self._cancel_event is not None:
                if not self._cancel_event.is_set():
                    self._cancel_event.set()
                    self._touch_locked()
            return self._snapshot_locked()

    def open_output_folder(self) -> dict[str, Any]:
        with self._lock:
            path, problem = _resolve_output_directory(
                self._output_directory, self._ui_language
            )
        if problem is not None or path is None:
            return self._with_notice(
                "warning", problem or self._t("validation.output_choose")
            )
        if not path.is_dir():
            return self._with_notice(
                "warning",
                self._t("notice.output_missing"),
            )
        self._open_folder_safely(path)
        return self.get_state()

    # Closing and shutdown

    def request_close_confirmation(self) -> None:
        with self._lock:
            self._next_event_locked("close_requested", {})

    def shutdown(self) -> None:
        """Cancel running work, then wait for workers to clean up before exit."""
        with self._lock:
            if self._import_cancel is not None:
                self._import_cancel.set()
            if self._cancel_event is not None:
                self._cancel_event.set()
            threads = (self._import_thread, self._convert_thread)
        current = threading.current_thread()
        for thread in threads:
            if thread is not None and thread is not current:
                thread.join()

    # Internal helpers (callers hold the lock unless stated otherwise)

    def _snapshot_locked(self) -> dict[str, Any]:
        analysis = self._analyse_locked()
        queue = []
        for index, entry in enumerate(self._queue):
            status = self._statuses.get(entry.id, EntryState())
            edit = self._edit_locked(entry)
            queue.append(
                {
                    "id": entry.id,
                    "directory": str(entry.directory),
                    "folder_name": entry.directory.name,
                    "pages": entry.pages,
                    "chapters": len(
                        {
                            image.chapter
                            for image in entry.images
                            if image.chapter is not None
                        }
                    ),
                    "input_bytes": entry.input_bytes,
                    "thumbnail": entry.thumbnail,
                    "number": self._effective_number_locked(entry, index),
                    "auto_number": self._start_volume + index,
                    "number_override": entry.number_override,
                    "is_manual": entry.number_override is not None,
                    "title": analysis.titles.get(entry.id),
                    "filename": analysis.filenames.get(entry.id),
                    "status": status.status,
                    "message": status.message,
                    "has_custom_processing": edit.processing.customized,
                    "compression_mode": edit.processing.compression_mode,
                    "processing_lossy": self._edit_uses_lossy_compression(edit, entry),
                    "has_page_edits": edit.has_page_edits(),
                    "included_pages": len(edit.included_order()),
                    "excluded_pages": len(edit.excluded),
                    "effective_cover_page": (
                        edit.effective_cover() + 1
                        if edit.effective_cover() is not None
                        else None
                    ),
                }
            )
        return {
            "version": self._state_version,
            "queue": queue,
            "summary": {
                "volumes": len(self._queue),
                "pages": sum(entry.pages for entry in self._queue),
                "input_bytes": sum(entry.input_bytes for entry in self._queue),
            },
            "settings": {
                "series": self._series,
                "author": self._author,
                "language": self._language,
                "start_volume": self._start_volume,
                "title_template": self._title_template,
                "direction": self._direction,
                "output_format": self._output_format,
                "output_directory": self._output_directory,
                "theme": self._theme,
                "ui_language": self._ui_language,
                "verify": self._verify,
                "open_output_after": self._open_output_after,
            },
            "translations": catalog(self._ui_language),
            "validation": analysis.validation,
            "importing": self._importing,
            "converting": self._converting,
            "pending_import_choice": self._pending_import_choice_payload_locked(),
            "cancelling": bool(
                self._cancel_event is not None and self._cancel_event.is_set()
            ),
            "report": self._report,
        }

    def _analyse_locked(self) -> _Analysis:
        errors: dict[str, str | None] = {
            "series": None,
            "author": None,
            "language": None,
        }
        clean_series: str | None = None
        try:
            clean_series = validate_text(self._series, self._t("field.series"))
        except KomiError as exc:
            errors["series"] = self._localize_exception(exc)
        try:
            validate_text(self._author, self._t("field.author"))
        except KomiError as exc:
            errors["author"] = self._localize_exception(exc)
        try:
            validate_text(self._language, self._t("field.language"))
        except InvalidMetadataError as exc:
            errors["language"] = self._localize_exception(exc)
        else:
            try:
                validate_metadata_values("Series", "Author", self._language)
            except InvalidMetadataError as exc:
                errors["language"] = self._localize_exception(exc)

        try:
            validate_title_template(self._title_template)
        except InvalidTitleTemplateError as exc:
            errors["title_template"] = self._localize_exception(exc)
        else:
            errors["title_template"] = None

        output_path, output_error = _resolve_output_directory(
            self._output_directory, self._ui_language
        )
        errors["output_directory"] = output_error

        try:
            suffix = OUTPUT_SUFFIXES[OutputFormat(self._output_format)]
        except (KeyError, ValueError):
            suffix = OUTPUT_SUFFIXES[OutputFormat.KEPUB]

        titles: dict[str, str | None] = {}
        filenames: dict[str, str | None] = {}
        for index, entry in enumerate(self._queue):
            title: str | None = None
            if clean_series is not None and errors["title_template"] is None:
                number = self._effective_number_locked(entry, index)
                try:
                    title = generate_title(clean_series, number, self._title_template)
                except KomiError:
                    title = None
            titles[entry.id] = title
            if title is not None:
                try:
                    filenames[entry.id] = filename_for_title(title, suffix)
                except ValueError:
                    filenames[entry.id] = None
            else:
                filenames[entry.id] = None

        filename_groups: dict[str, list[str]] = {}
        for entry in self._queue:
            filename = filenames.get(entry.id)
            if filename:
                filename_groups.setdefault(filename.casefold(), []).append(entry.id)
        filename_conflicts = [
            {
                "filename": filenames[ids[0]],
                "ids": ids,
                "volume_numbers": [
                    self._effective_number_locked(self._queue[index], index)
                    for index, entry in enumerate(self._queue)
                    if entry.id in ids
                ],
            }
            for ids in filename_groups.values()
            if len(ids) > 1
        ]

        existing_outputs: list[dict[str, str]] = []
        output_path_errors: list[str] = []
        if output_path is not None:
            for entry in self._queue:
                filename = filenames.get(entry.id)
                if not filename:
                    continue
                destination = output_path / filename
                try:
                    present = destination.exists() or destination.is_symlink()
                except OSError as exc:
                    output_path_errors.append(
                        self._t(
                            "validation.output_inspect_failed",
                            path=destination,
                            message=str(exc),
                        )
                    )
                    continue
                if present:
                    if destination.is_file():
                        existing_outputs.append(
                            {
                                "id": entry.id,
                                "filename": filename,
                                "path": str(destination),
                            }
                        )
                    else:
                        output_path_errors.append(
                            self._t("validation.output_not_regular", path=destination)
                        )

        preview: str | None = None
        preview_error: str | None = None
        if clean_series is None:
            preview_error = self._t("validation.preview_enter_series")
        elif errors["title_template"] is not None:
            preview_error = self._t("validation.preview_fix_template")
        else:
            preview_number = (
                self._effective_number_locked(self._queue[0], 0)
                if self._queue
                else self._start_volume
            )
            try:
                preview = generate_title(
                    clean_series, preview_number, self._title_template
                )
            except KomiError as exc:
                preview_error = self._localize_exception(exc)

        blocking: list[str] = []
        if self._importing:
            blocking.append(self._t("blocking.importing"))
        if self._converting:
            blocking.append(self._t("blocking.converting"))
        if not self._queue:
            blocking.append(self._t("blocking.queue_empty"))
        for key in ("series", "author", "language"):
            if errors[key] is not None:
                blocking.append(errors[key])
        if errors["title_template"] is not None:
            blocking.append(self._t("blocking.fix_template"))
        if errors["output_directory"] is not None:
            blocking.append(errors["output_directory"])
        if filename_conflicts:
            blocking.append(self._t("blocking.filename_conflicts"))
        blocking.extend(output_path_errors)

        validation = {
            "series_error": errors["series"],
            "author_error": errors["author"],
            "language_error": errors["language"],
            "title_template_error": errors["title_template"],
            "output_directory_error": errors["output_directory"],
            "title_preview": preview,
            "title_preview_error": preview_error,
            "filename_conflicts": filename_conflicts,
            "existing_outputs": existing_outputs,
            "output_path_errors": output_path_errors,
            "can_convert": not blocking,
            "blocking": blocking,
        }
        return _Analysis(validation=validation, titles=titles, filenames=filenames)

    def _effective_number_locked(self, entry: QueueEntry, index: int) -> int:
        if entry.number_override is not None:
            return entry.number_override
        return self._start_volume + index

    def _reset_conversion_results_locked(self) -> None:
        self._statuses = {entry.id: EntryState() for entry in self._queue}
        self._report = None

    def _reject_queue_change_locked(self) -> bool:
        if self._importing or self._converting:
            self._notice_locked("warning", self._t("notice.queue_locked"))
            return True
        return False

    def _find_entry_locked(self, entry_id: Any) -> QueueEntry | None:
        if not isinstance(entry_id, str):
            return None
        return next((entry for entry in self._queue if entry.id == entry_id), None)

    def _edit_locked(self, entry: QueueEntry) -> VolumeEdit:
        edit = self._edits.get(entry.id)
        if edit is None:
            edit = VolumeEdit(page_order=list(range(len(entry.images))))
            self._edits[entry.id] = edit
        return edit

    @staticmethod
    def _edit_uses_lossy_compression(edit: VolumeEdit, entry: QueueEntry) -> bool:
        if not edit.processing.enabled:
            return False
        return any(
            output_format_for(edit.processing, entry.images[index].format) == "JPEG"
            for index in edit.included_order()
        )

    def _t(self, key: str, **params: object) -> str:
        return translate(self._ui_language, key, **params)

    def _tp(self, key: str, count: int, **params: object) -> str:
        return translate_plural(self._ui_language, key, count, **params)

    def _localize_exception(self, exc: BaseException) -> str:
        return _friendly_exception(exc, self._ui_language)

    def _result_message(self, result: Any) -> str:
        code = getattr(result, "message_code", None)
        if not code:
            return result.message
        localized = translate(
            self._ui_language, code, **getattr(result, "message_params", {})
        )
        return localized if localized != code else result.message

    def _startup_warning(self, warning: str) -> str:
        if warning.startswith("Could not read saved settings"):
            parts = warning.split(": ", 1)
            return self._t(
                "notice.settings_read_failed",
                message=parts[1] if len(parts) == 2 else warning,
            )
        if warning.startswith("Saved settings were not valid JSON"):
            return self._t("notice.settings_invalid_json")
        if warning.startswith("Saved settings were not a JSON object"):
            return self._t("notice.settings_invalid_object")
        if warning.startswith("Some saved settings were invalid"):
            return self._t("notice.settings_invalid_fields")
        return warning

    def _persist_preferences_locked(self) -> None:
        language = self._language
        try:
            validate_metadata_values("Series", "Author", language)
        except InvalidMetadataError:
            language = self._preferences.language
        template = self._title_template
        try:
            validate_title_template(template)
        except InvalidTitleTemplateError:
            template = self._preferences.title_template
        _path, output_problem = _resolve_output_directory(
            self._output_directory, self._ui_language
        )
        output_directory = (
            self._output_directory
            if output_problem is None
            else self._preferences.last_output_directory
        )
        candidate = Preferences(
            theme=self._theme,
            ui_language=self._ui_language,
            output_format=self._output_format,
            direction=self._direction,
            language=language,
            title_template=template,
            last_output_directory=output_directory,
            verify=self._verify,
            open_output_after=self._open_output_after,
        )
        if candidate == self._preferences:
            return
        try:
            save_preferences(candidate, self._settings_path)
        except OSError as exc:
            self._notice_locked(
                "warning",
                self._t("notice.preferences_save_failed", message=str(exc)),
            )
            return
        self._preferences = candidate

    def _open_folder_safely(self, path: Path) -> None:
        try:
            self._open_folder(path)
        except Exception as exc:
            logger.exception("Could not open output folder %s", path)
            self._notice(
                "error",
                self._t("notice.open_folder_failed", message=str(exc)),
            )

    def _notice(self, tone: str, message: str) -> None:
        with self._lock:
            self._notice_locked(tone, message)

    def _with_notice(self, tone: str, message: str) -> dict[str, Any]:
        with self._lock:
            self._notice_locked(tone, message)
            return self._snapshot_locked()

    def _notice_locked(self, tone: str, message: str) -> None:
        if len(message) > MAX_NOTICE_LENGTH:
            message = message[: MAX_NOTICE_LENGTH - 3] + "..."
        self._next_event_locked("notice", {"tone": tone, "message": message})

    def _next_event_locked(self, kind: str, payload: dict[str, Any]) -> dict[str, Any]:
        event: dict[str, Any] = {"id": self._next_event_id, "kind": kind}
        event.update(payload)
        self._next_event_id += 1
        self._events.append(event)
        return event

    def _touch_locked(self) -> None:
        self._state_version += 1

    @staticmethod
    def _non_negative_int(value: Any) -> int:
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            return 0
        return value


class KomiApi:
    """Small explicit JavaScript API. Only these public methods are exposed."""

    def __init__(self, controller: KomiController) -> None:
        self._controller = controller
        self._window = None
        self._allow_close = False

    def _bind_window(self, window: Any) -> None:
        self._window = window

    def get_state(self) -> dict[str, Any]:
        return self._controller.get_state()

    def poll_events(self, cursor: int = 0, state_version: int = 0) -> dict[str, Any]:
        return self._controller.poll_events(cursor, state_version)

    def choose_volumes(self) -> dict[str, Any]:
        paths = self._folder_dialog(allow_multiple=True)
        if not paths:
            return self._controller.get_state()
        return self._controller.start_import(list(paths), mode="volumes")

    def choose_series(self) -> dict[str, Any]:
        paths = self._folder_dialog(allow_multiple=False)
        if not paths:
            return self._controller.get_state()
        return self._controller.start_import(list(paths), mode="series")

    def choose_output_directory(self) -> dict[str, Any]:
        state = self._controller.get_state()
        initial = state["settings"]["output_directory"]
        initial_dir = (
            initial if initial and Path(initial).is_dir() else str(Path.home())
        )
        paths = self._file_dialog(initial_dir, allow_multiple=False)
        if not paths:
            return self._controller.get_state()
        return self._controller.update_settings({"output_directory": str(paths[0])})

    def update_settings(self, patch: dict[str, Any]) -> dict[str, Any]:
        return self._controller.update_settings(patch)

    def reorder_queue(self, ids: list[str]) -> dict[str, Any]:
        return self._controller.reorder_queue(ids)

    def remove_volume(self, entry_id: str) -> dict[str, Any]:
        return self._controller.remove_volume(entry_id)

    def clear_queue(self) -> dict[str, Any]:
        return self._controller.clear_queue()

    def set_volume_number(self, entry_id: str, value: Any) -> dict[str, Any]:
        return self._controller.set_volume_number(entry_id, value)

    def reset_volume_numbers(self) -> dict[str, Any]:
        return self._controller.reset_volume_numbers()

    def resolve_import_choice(self, choice: str) -> dict[str, Any]:
        return self._controller.resolve_import_choice(choice)

    def get_volume_editor(self, entry_id: str) -> dict[str, Any]:
        return self._controller.get_volume_editor(entry_id)

    def get_editor_thumbnail(self, entry_id: str, page_index: int) -> dict[str, Any]:
        return self._controller.get_editor_thumbnail(entry_id, page_index)

    def preview_processing(
        self, entry_id: str, page_index: int, settings: dict[str, Any]
    ) -> dict[str, Any]:
        return self._controller.preview_processing(entry_id, page_index, settings)

    def apply_volume_editor(
        self, entry_id: str, payload: dict[str, Any]
    ) -> dict[str, Any]:
        return self._controller.apply_volume_editor(entry_id, payload)

    def copy_processing_settings(
        self, source_id: str, target_ids: list[str] | None = None
    ) -> dict[str, Any]:
        return self._controller.copy_processing_settings(source_id, target_ids)

    def start_conversion(self, conflict_mode: str | None = None) -> dict[str, Any]:
        return self._controller.start_conversion(conflict_mode)

    def cancel_conversion(self) -> dict[str, Any]:
        return self._controller.cancel_conversion()

    def open_output_folder(self) -> dict[str, Any]:
        return self._controller.open_output_folder()

    def confirm_exit(self) -> bool:
        self._controller.shutdown()
        self._allow_close = True
        if self._window is not None:
            self._window.destroy()
        return True

    def _on_native_drop(self, event: Any) -> None:
        """Receive genuine filesystem paths from pywebview's DOM drop handler."""
        files: Any = []
        try:
            files = event["dataTransfer"]["files"]
        except (KeyError, TypeError):
            pass
        paths: list[str] = []
        for file_info in files or []:
            if isinstance(file_info, dict):
                full_path = file_info.get("pywebviewFullPath")
                if isinstance(full_path, str) and full_path:
                    paths.append(full_path)
        if paths:
            self._controller.start_import(paths, mode="auto")
        elif files:
            self._controller._notice(
                "warning",
                self._controller._t("notice.drop_paths_unreadable"),
            )

    def _folder_dialog(self, *, allow_multiple: bool) -> Sequence[str] | None:
        return self._file_dialog(str(Path.home()), allow_multiple=allow_multiple)

    def _file_dialog(
        self, initial_directory: str, *, allow_multiple: bool
    ) -> Sequence[str] | None:
        if self._window is None:
            return None
        import webview

        try:
            return self._window.create_file_dialog(
                webview.FileDialog.FOLDER,
                directory=initial_directory,
                allow_multiple=allow_multiple,
            )
        except Exception as exc:
            logger.exception("Folder dialog failed")
            self._controller._notice(
                "error",
                self._controller._t("notice.folder_picker_failed", message=str(exc)),
            )
            return None


def launch_gui(debug: bool = False) -> int:
    """Create the native window, wire native drop handling, and start pywebview."""
    import webview
    from webview.dom import DOMEventHandler

    controller = KomiController()
    api = KomiApi(controller)
    state = controller.get_state()
    initial_theme = state["settings"]["theme"]
    background = _window_background(initial_theme)

    webview.settings["ALLOW_FILE_URLS"] = True
    webview.settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"] = False
    webview.settings["OPEN_DEVTOOLS_IN_DEBUG"] = False

    window = webview.create_window(
        "Komi",
        url=UI_INDEX.as_uri(),
        js_api=api,
        width=1200,
        height=780,
        min_size=(900, 600),
        resizable=True,
        background_color=background,
        text_select=True,
        zoomable=False,
    )
    api._bind_window(window)

    def on_closing() -> bool | None:
        if api._allow_close:
            return None
        if controller.is_busy():
            controller.request_close_confirmation()
            return False
        return None

    window.events.closing += on_closing

    def bind_drop_events() -> None:
        # DOMEventHandler gives Python the real paths supplied by WebView2.
        window.dom.document.events.drop += DOMEventHandler(
            api._on_native_drop,
            prevent_default=True,
        )

    requested_gui = "edgechromium" if sys.platform == "win32" else None
    webview.start(
        func=bind_drop_events,
        gui=requested_gui,
        debug=debug,
        http_server=False,
        private_mode=True,
    )
    return 0


def _validate_setting_value(
    key: str, value: Any, language: str = "en"
) -> tuple[str | None, Any]:
    if key in {"series", "author", "title_template"}:
        if not isinstance(value, str) or len(value) > 500:
            return translate(language, "validation.text_too_long"), None
        return None, value
    if key == "language":
        if not isinstance(value, str) or len(value) > 64:
            return translate(language, "validation.language_tag_short"), None
        return None, value
    if key == "output_directory":
        if not isinstance(value, str) or len(value) > 4096:
            return translate(language, "validation.output_path_invalid"), None
        return None, value
    if key == "start_volume":
        number = _as_positive_int(value)
        if number is None:
            return translate(language, "validation.start_volume_positive"), None
        return None, number
    if key in _CHOICES:
        choices = _CHOICES[key]
        if not isinstance(value, str) or value not in choices:
            return (
                translate(
                    language,
                    "validation.choice",
                    field=translate(language, f"field.{key}"),
                    choices=", ".join(choices),
                ),
                None,
            )
        return None, value
    if key in {"verify", "open_output_after"}:
        if type(value) is not bool:
            return translate(language, "validation.preference_toggle"), None
        return None, value
    return translate(language, "validation.setting_unsupported"), None


def _resolve_output_directory(
    raw: str, language: str = "en"
) -> tuple[Path | None, str | None]:
    if not isinstance(raw, str) or not raw.strip():
        return None, translate(language, "validation.output_choose")
    if len(raw) > 4096 or "\x00" in raw:
        return None, translate(language, "validation.output_path_invalid")
    if sys.platform == "win32" and any(
        character in '<>"|?*' or ord(character) < 32 for character in raw
    ):
        return None, translate(language, "validation.output_windows_chars")
    try:
        path = Path(raw.strip()).expanduser()
        if path.exists():
            if not path.is_dir():
                return None, translate(language, "validation.output_path_file")
            return path.resolve(), None
        ancestor = path
        while not ancestor.exists():
            parent = ancestor.parent
            if parent == ancestor:
                return None, translate(language, "validation.output_drive_missing")
            ancestor = parent
        if not ancestor.is_dir():
            return None, translate(language, "validation.output_parent_not_folder")
        return path.resolve(strict=False), None
    except (OSError, RuntimeError, ValueError) as exc:
        return None, translate(language, "validation.output_unusable", message=str(exc))


def _make_thumbnail(
    image_path: Path, *, bounds: tuple[int, int] = THUMBNAIL_BOUNDS
) -> str | None:
    """Encode a small JPEG data URL from the first page without touching the source."""
    try:
        with Image.open(image_path) as source:
            source.seek(0)
            converted = source.convert("RGBA")
            try:
                thumbnail = ImageOps.contain(
                    converted, bounds, Image.Resampling.LANCZOS
                )
            finally:
                converted.close()
            background = Image.new("RGB", thumbnail.size, THUMBNAIL_BACKGROUND)
            try:
                background.paste(thumbnail, mask=thumbnail.getchannel("A"))
                buffer = BytesIO()
                background.save(buffer, format="JPEG", quality=84)
            finally:
                thumbnail.close()
                background.close()
        return "data:image/jpeg;base64," + base64.b64encode(buffer.getvalue()).decode(
            "ascii"
        )
    except Exception:
        logger.warning("Could not generate thumbnail for %s", image_path, exc_info=True)
        return None


def _preview_payload(image: Image.Image) -> dict[str, Any]:
    """Return a bounded, lossless PNG preview while reporting full output size."""
    width, height = image.size
    if max(width, height) > PREVIEW_MAX_EDGE:
        preview = ImageOps.contain(
            image, (PREVIEW_MAX_EDGE, PREVIEW_MAX_EDGE), Image.Resampling.LANCZOS
        )
    else:
        preview = image.copy()
    try:
        buffer = BytesIO()
        preview.save(buffer, format="PNG", compress_level=3)
        return {
            "image": "data:image/png;base64,"
            + base64.b64encode(buffer.getvalue()).decode("ascii"),
            "width": width,
            "height": height,
            "preview_width": preview.width,
            "preview_height": preview.height,
        }
    finally:
        preview.close()


def _path_key(path: Path) -> str:
    return os.path.normcase(str(path.resolve(strict=False)))


def _short_path(raw: str) -> str:
    try:
        return Path(raw).name or raw
    except (OSError, ValueError):
        return raw


def _as_positive_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value >= 1 else None
    if isinstance(value, str):
        text = value.strip()
        if re.fullmatch(r"[0-9]{1,12}", text):
            number = int(text)
            return number if number >= 1 else None
    return None


def _friendly_exception(exc: BaseException, language: str = "en") -> str:
    if isinstance(exc, KomiError):
        if isinstance(exc, ProcessingError):
            return exc.localized(language)
        if exc.code is not None:
            localized = translate(language, exc.code, **exc.params)
            if localized != exc.code:
                return localized
        return str(exc)
    if isinstance(exc, OSError):
        return translate(language, "common.file_operation_failed", message=str(exc))
    return translate(
        language,
        "common.unexpected_error",
        type=type(exc).__name__,
        message=str(exc),
    )


def _volume_fraction(event: ProgressEvent, verify: bool) -> float:
    ratio = event.progress
    if event.stage is ProgressStage.CONVERTING:
        return ratio * (0.85 if verify else 1.0)
    if event.stage is ProgressStage.VERIFYING:
        return 0.85 + 0.15 * ratio
    if event.stage is ProgressStage.CANCELLED:
        return ratio
    if event.stage in (
        ProgressStage.COMPLETED,
        ProgressStage.SKIPPED,
        ProgressStage.FAILED,
    ):
        return 1.0
    return 0.0


def _window_background(theme: str) -> str:
    if theme == "light":
        return "#F6F6F7"
    if theme == "system":
        try:
            import winreg

            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize",
            ) as key:
                light, _ = winreg.QueryValueEx(key, "AppsUseLightTheme")
            return "#F6F6F7" if light else "#101113"
        except (ImportError, OSError):
            return "#101113"
    return "#101113"


def _open_folder_default(path: Path) -> None:
    if sys.platform == "win32":
        os.startfile(str(path))  # type: ignore[attr-defined]
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(path)])
    else:
        subprocess.Popen(["xdg-open", str(path)])


def configure_logging() -> Path:
    """Write concise diagnostics to a local log file; never include image bytes."""
    log_directory = default_settings_path().parent
    log_directory.mkdir(parents=True, exist_ok=True)
    log_path = log_directory / "komi.log"
    handler = logging.FileHandler(log_path, encoding="utf-8")
    handler.setFormatter(
        logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    )
    root = logging.getLogger("komi")
    root.setLevel(logging.INFO)
    if not any(
        isinstance(existing, logging.FileHandler)
        and Path(existing.baseFilename) == log_path
        for existing in root.handlers
    ):
        root.addHandler(handler)
    root.propagate = False
    return log_path


def main(debug: bool = False) -> int:
    """CLI-free GUI entry point used when main.py is launched without arguments."""
    try:
        configure_logging()
    except OSError:
        # Logging is helpful diagnostics, never a reason to block the application.
        pass
    try:
        return launch_gui(debug=debug)
    except Exception as exc:
        logger.exception("Komi GUI failed to start")
        try:
            preferences, _warning = load_preferences()
            language = normalize_language(preferences.ui_language)
        except Exception:
            language = DEFAULT_UI_LANGUAGE
        try:
            import webview

            webview.create_window(
                "Komi",
                html=(
                    "<html><body style='font-family:Segoe UI;padding:32px'>"
                    f"<h1>{_html_escape(translate(language, 'startup.error_title'))}</h1>"
                    f"<p>{_html_escape(str(exc))}</p>"
                    f"<p>{_html_escape(translate(language, 'startup.error_log_hint'))}</p>"
                    "</body></html>"
                ),
                width=620,
                height=300,
            )
            webview.start()
        except Exception:
            print(
                translate(language, "startup.error_console", message=exc),
                file=sys.stderr,
            )
        return 1


def _html_escape(text: str) -> str:
    import html

    return html.escape(text, quote=True)


if __name__ == "__main__":
    raise SystemExit(main())
