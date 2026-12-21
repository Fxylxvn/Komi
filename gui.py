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
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from typing import Any

from PIL import Image, ImageOps

from core.converter import (
    OUTPUT_SUFFIXES,
    ConversionCancelled,
    ConversionOptions,
    OutputFormat,
    ProgressEvent,
    ProgressStage,
    ReadingDirection,
    ResultStatus,
    convert,
)
from core.errors import KomiError
from core.metadata import (
    InvalidMetadataError,
    InvalidTitleTemplateError,
    filename_for_title,
    generate_title,
    validate_metadata_values,
    validate_text,
    validate_title_template,
)
from core.scanner import (
    SUPPORTED_SUFFIXES,
    ScanError,
    discover_volume_directories,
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
THUMBNAIL_BACKGROUND = (34, 36, 40)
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
        "verify",
        "open_output_after",
    }
)
_JOB_INDEPENDENT_FIELDS = frozenset({"theme", "verify", "open_output_after"})
_CHOICES = {
    "direction": DIRECTIONS,
    "output_format": OUTPUT_FORMATS,
    "theme": THEMES,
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
    pages: int
    input_bytes: int
    thumbnail: str | None
    number_override: int | None = None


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
        self._verify = self._preferences.verify
        self._open_output_after = self._preferences.open_output_after

        self._queue: list[QueueEntry] = []
        self._statuses: dict[str, EntryState] = {}
        self._next_entry_id = 1
        self._report: dict[str, Any] | None = None
        self._events: list[dict[str, Any]] = []
        self._next_event_id = 1
        self._state_version = 1

        self._importing = False
        self._converting = False
        self._import_cancel: threading.Event | None = None
        self._cancel_event: threading.Event | None = None
        self._import_thread: threading.Thread | None = None
        self._convert_thread: threading.Thread | None = None
        self._open_folder = open_folder or _open_folder_default

        if warning is not None:
            self._notice_locked("warning", warning)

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
            return self._with_notice(
                "error", "Settings must be sent as a set of fields."
            )
        with self._lock:
            if not patch:
                return self._snapshot_locked()
            if any(not isinstance(key, str) for key in patch):
                self._notice_locked("error", "That setting is not supported.")
                return self._snapshot_locked()
            unknown = set(patch) - _SETTINGS_FIELDS
            if unknown:
                self._notice_locked("error", "That setting is not supported.")
                return self._snapshot_locked()
            busy = self._importing or self._converting
            if busy and any(key not in _JOB_INDEPENDENT_FIELDS for key in patch):
                self._notice_locked(
                    "warning", "Conversion settings are locked while Komi is busy."
                )
                return self._snapshot_locked()

            normalized: dict[str, Any] = {}
            for key, value in patch.items():
                problem, clean_value = _validate_setting_value(key, value)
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
                self._notice_locked("error", "The volume order request was not valid.")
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
                self._notice_locked("error", "That volume is not in the queue.")
                return self._snapshot_locked()
            remaining = [entry for entry in self._queue if entry.id != entry_id]
            if len(remaining) == len(self._queue):
                self._notice_locked("error", "That volume is not in the queue.")
                return self._snapshot_locked()
            self._queue = remaining
            self._statuses.pop(entry_id, None)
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
                self._notice_locked("error", "That volume is not in the queue.")
                return self._snapshot_locked()
            if number is None:
                self._notice_locked(
                    "error", "Volume numbers must be positive whole numbers."
                )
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

    # Imports

    def start_import(
        self, raw_paths: Sequence[str] | str, mode: str = "volumes"
    ) -> dict[str, Any]:
        """Start a background import from validated dialog or native-drop paths."""
        if mode not in _IMPORT_MODES:
            return self._with_notice("error", "That import type is not supported.")
        if isinstance(raw_paths, str):
            raw_paths = [raw_paths]
        if not isinstance(raw_paths, (list, tuple)) or any(
            not isinstance(raw, str) or not raw or len(raw) > 4096 for raw in raw_paths
        ):
            return self._with_notice(
                "error", "The selected folder paths were not valid."
            )
        with self._lock:
            if self._importing or self._converting:
                self._notice_locked(
                    "warning", "Komi is already working on another task."
                )
                return self._snapshot_locked()
            if not raw_paths:
                return self._snapshot_locked()
            self._importing = True
            self._import_cancel = threading.Event()
            self._touch_locked()
            self._next_event_locked("import_started", {"mode": mode})
            state = self._snapshot_locked()
            thread = threading.Thread(
                target=self._import_worker,
                args=(list(raw_paths), mode, self._import_cancel),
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
                        f"Could not access the dropped item '{_short_path(raw)}'. "
                        "It may have moved or be unreadable.",
                    )
                    continue
                if not path.is_dir():
                    self._notice(
                        "warning",
                        f"'{path.name or _short_path(raw)}' is not a folder. "
                        "Drop volume folders or a series folder instead.",
                    )
                    continue
                resolved_paths.append(path)

            with self._lock:
                exclude, _error = _resolve_output_directory(self._output_directory)

            units: list[_ImportUnit] = []
            for path in resolved_paths:
                if cancel_event.is_set():
                    break
                has_images = _has_direct_images(path)
                if mode == "series" and has_images:
                    self._notice(
                        "info",
                        f"'{path.name}' is a single volume folder. "
                        "Add it with Add folder.",
                    )
                    continue
                if has_images and mode in ("volumes", "auto"):
                    units.append(_ImportUnit(path, None))
                    continue

                if mode == "volumes":
                    try:
                        child_volumes = discover_volume_directories(
                            path, exclude=exclude
                        )
                    except ScanError:
                        child_volumes = []
                    if child_volumes:
                        self._notice(
                            "info",
                            f"'{path.name}' looks like a series folder. "
                            "Use Import series to add its volumes.",
                        )
                        continue
                    units.append(_ImportUnit(path, None))
                    continue

                # Import series and auto mode: immediate subfolders are volumes.
                try:
                    children = discover_volume_directories(path, exclude=exclude)
                except ScanError as exc:
                    self._notice("warning", f"{path.name}: {exc}")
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
                    f"{already_in_queue} folder"
                    f"{'s were' if already_in_queue != 1 else ' was'} already in the queue.",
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
                            pages=len(volume.images),
                            input_bytes=sum(image.byte_size for image in volume.images),
                            thumbnail=thumbnail,
                        )
                        self._next_entry_id += 1
                        self._queue.append(entry)
                        self._statuses[entry.id] = EntryState()
                        self._reset_conversion_results_locked()
                        added += 1
                        if unit.series_parent_name and not self._series.strip():
                            self._series = unit.series_parent_name
                    # A newly added volume is always left in automatic numbering mode.
                except Exception as exc:
                    logger.info("Import skipped %s: %s", unit.directory, exc)
                    self._notice("warning", f"{name}: {_friendly_exception(exc)}")
                processed += 1
                self._emit_import_progress(processed, total, name, added)

            if added and not cancel_event.is_set():
                self._notice(
                    "success",
                    f"Imported {added} volume{'s' if added != 1 else ''}.",
                )
            elif cancel_event.is_set():
                self._notice("info", "Import cancelled.")
        except Exception as exc:  # defensive: never lose the worker silently
            logger.exception("Unexpected import failure")
            self._notice(
                "error",
                f"Import stopped unexpectedly: {type(exc).__name__}: {exc}",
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
            return self._with_notice("error", "That overwrite choice is not valid.")
        with self._lock:
            if self._importing or self._converting:
                self._notice_locked(
                    "warning", "Komi is already working on another task."
                )
                return self._snapshot_locked()
            analysis = self._analyse_locked()
            validation = analysis.validation
            if not validation["can_convert"]:
                reason = (
                    validation["blocking"][0]
                    if validation["blocking"]
                    else "Conversion cannot start."
                )
                self._notice_locked("warning", reason)
                return self._snapshot_locked()
            existing = validation["existing_outputs"]
            if existing and conflict_mode not in ("skip_existing", "replace_existing"):
                self._notice_locked(
                    "warning",
                    "Some output files already exist. Choose whether to skip or replace them.",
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
                    self._output_directory
                )
            except (KomiError, ValueError) as exc:
                self._notice_locked("warning", _friendly_exception(exc))
                return self._snapshot_locked()
            if output_directory is None:
                self._notice_locked(
                    "warning", output_problem or "Choose an output folder."
                )
                return self._snapshot_locked()

            items: list[_ConversionItem] = []
            for index, entry in enumerate(self._queue):
                title = analysis.titles.get(entry.id)
                filename = analysis.filenames.get(entry.id)
                number = self._effective_number_locked(entry, index)
                if title is None or filename is None:
                    self._notice_locked(
                        "warning", "Resolve the highlighted settings before converting."
                    )
                    return self._snapshot_locked()
                items.append(
                    _ConversionItem(
                        id=entry.id,
                        directory=entry.directory,
                        number=number,
                        title=title,
                        destination=output_directory / filename,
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
                        state.message = _friendly_exception(exc)
                    continue

                result = report.results[0]
                with self._lock:
                    state = self._statuses[item.id]
                    state.status = (
                        "completed"
                        if result.status is ResultStatus.CONVERTED
                        else result.status.value
                    )
                    state.message = result.message
                if result.status is ResultStatus.CONVERTED:
                    converted_output_bytes += result.output_bytes
        except Exception as exc:
            unexpected = exc
            logger.exception("Conversion worker stopped unexpectedly")
            with self._lock:
                self._notice_locked(
                    "error",
                    f"Conversion stopped unexpectedly: {type(exc).__name__}: {exc}",
                )
                for item in job.items:
                    state = self._statuses.get(item.id)
                    if state is not None and state.status in (
                        "pending",
                        "converting",
                        "verifying",
                    ):
                        state.status = "failed"
                        state.message = "Conversion stopped unexpectedly."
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
            path, problem = _resolve_output_directory(self._output_directory)
        if problem is not None or path is None:
            return self._with_notice("warning", problem or "Choose an output folder.")
        if not path.is_dir():
            return self._with_notice(
                "warning",
                "The output folder does not exist yet. Convert a volume first.",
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
            queue.append(
                {
                    "id": entry.id,
                    "directory": str(entry.directory),
                    "folder_name": entry.directory.name,
                    "pages": entry.pages,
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
                "verify": self._verify,
                "open_output_after": self._open_output_after,
            },
            "validation": analysis.validation,
            "importing": self._importing,
            "converting": self._converting,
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
            clean_series = validate_text(self._series, "Series")
        except KomiError as exc:
            errors["series"] = str(exc)
        try:
            validate_text(self._author, "Author")
        except KomiError as exc:
            errors["author"] = str(exc)
        try:
            validate_metadata_values("Series", "Author", self._language)
        except InvalidMetadataError as exc:
            errors["language"] = str(exc)

        try:
            validate_title_template(self._title_template)
        except InvalidTitleTemplateError as exc:
            errors["title_template"] = str(exc)
        else:
            errors["title_template"] = None

        output_path, output_error = _resolve_output_directory(self._output_directory)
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
                        f"Could not inspect output file '{destination}': {exc}"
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
                            f"The output path is not a regular file: {destination}"
                        )

        preview: str | None = None
        preview_error: str | None = None
        if clean_series is None:
            preview_error = "Enter a series name to preview titles."
        elif errors["title_template"] is not None:
            preview_error = "Fix the title template to preview titles."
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
                preview_error = str(exc)

        blocking: list[str] = []
        if self._importing:
            blocking.append("Import is still in progress.")
        if self._converting:
            blocking.append("A conversion is already running.")
        if not self._queue:
            blocking.append("Add at least one volume to convert.")
        for key in ("series", "author", "language"):
            if errors[key] is not None:
                blocking.append(errors[key])
        if errors["title_template"] is not None:
            blocking.append("Fix the title template.")
        if errors["output_directory"] is not None:
            blocking.append(errors["output_directory"])
        if filename_conflicts:
            blocking.append("Resolve duplicate output filenames before converting.")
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
            self._notice_locked(
                "warning", "Queue changes are unavailable while a job is running."
            )
            return True
        return False

    def _find_entry_locked(self, entry_id: Any) -> QueueEntry | None:
        if not isinstance(entry_id, str):
            return None
        return next((entry for entry in self._queue if entry.id == entry_id), None)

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
        _path, output_problem = _resolve_output_directory(self._output_directory)
        output_directory = (
            self._output_directory
            if output_problem is None
            else self._preferences.last_output_directory
        )
        candidate = Preferences(
            theme=self._theme,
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
            self._notice_locked("warning", f"Preferences could not be saved: {exc}")
            return
        self._preferences = candidate

    def _open_folder_safely(self, path: Path) -> None:
        try:
            self._open_folder(path)
        except Exception as exc:
            logger.exception("Could not open output folder %s", path)
            self._notice("error", f"Could not open the output folder: {exc}")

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
                "Komi could not read the dropped folder paths. Use Add folder instead.",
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
                "error", f"Could not open the folder picker: {exc}"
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


def _validate_setting_value(key: str, value: Any) -> tuple[str | None, Any]:
    if key in {"series", "author", "title_template"}:
        if not isinstance(value, str) or len(value) > 500:
            return "That text value is too long or is not text.", None
        return None, value
    if key == "language":
        if not isinstance(value, str) or len(value) > 64:
            return "Language must be a short BCP 47 tag.", None
        return None, value
    if key == "output_directory":
        if not isinstance(value, str) or len(value) > 4096:
            return "That output path is not valid.", None
        return None, value
    if key == "start_volume":
        number = _as_positive_int(value)
        if number is None:
            return "Starting volume must be a positive whole number.", None
        return None, number
    if key in _CHOICES:
        choices = _CHOICES[key]
        if not isinstance(value, str) or value not in choices:
            return (
                f"{key.replace('_', ' ').capitalize()} must be one of: {', '.join(choices)}.",
                None,
            )
        return None, value
    if key in {"verify", "open_output_after"}:
        if type(value) is not bool:
            return "That preference must be on or off.", None
        return None, value
    return "That setting is not supported.", None


def _resolve_output_directory(raw: str) -> tuple[Path | None, str | None]:
    if not isinstance(raw, str) or not raw.strip():
        return None, "Choose an output folder."
    if len(raw) > 4096 or "\x00" in raw:
        return None, "That output path is not valid."
    if sys.platform == "win32" and any(
        character in '<>"|?*' or ord(character) < 32 for character in raw
    ):
        return None, "The output path contains characters Windows does not allow."
    try:
        path = Path(raw.strip()).expanduser()
        if path.exists():
            if not path.is_dir():
                return None, "That output path is a file. Choose a folder."
            return path.resolve(), None
        ancestor = path
        while not ancestor.exists():
            parent = ancestor.parent
            if parent == ancestor:
                return None, "The output drive or folder does not exist."
            ancestor = parent
        if not ancestor.is_dir():
            return None, "A parent of the output path is not a folder."
        return path.resolve(strict=False), None
    except (OSError, RuntimeError, ValueError) as exc:
        return None, f"Could not use that output folder: {exc}"


def _make_thumbnail(image_path: Path) -> str | None:
    """Encode a small JPEG data URL from the first page without touching the source."""
    try:
        with Image.open(image_path) as source:
            source.seek(0)
            converted = source.convert("RGBA")
            try:
                thumbnail = ImageOps.contain(
                    converted, THUMBNAIL_BOUNDS, Image.Resampling.LANCZOS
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


def _has_direct_images(directory: Path) -> bool:
    try:
        return any(
            entry.is_file() and entry.suffix.lower() in SUPPORTED_SUFFIXES
            for entry in directory.iterdir()
        )
    except OSError:
        return False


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


def _friendly_exception(exc: BaseException) -> str:
    if isinstance(exc, KomiError):
        return str(exc)
    if isinstance(exc, OSError):
        return f"File operation failed: {exc}"
    return f"{type(exc).__name__}: {exc}"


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
            import webview

            webview.create_window(
                "Komi",
                html=(
                    "<html><body style='font-family:Segoe UI;padding:32px'>"
                    "<h1>Komi could not start</h1>"
                    f"<p>{_html_escape(str(exc))}</p>"
                    "<p>See the Komi log in your local application data folder.</p>"
                    "</body></html>"
                ),
                width=620,
                height=300,
            )
            webview.start()
        except Exception:
            print(f"Komi could not start: {exc}", file=sys.stderr)
        return 1


def _html_escape(text: str) -> str:
    import html

    return html.escape(text, quote=True)


if __name__ == "__main__":
    raise SystemExit(main())
