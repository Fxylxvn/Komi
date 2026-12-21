"""GUI-facing backend tests using synthetic folders and a fake native window."""

from __future__ import annotations

import base64
import io
import sys
import threading
import time
import zipfile
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace

import pytest
import webview
from PIL import Image

import gui
from core.cbz import validate_cbz
from core.converter import ConversionCancelled, ProgressEvent, ProgressStage
from core.scanner import scan_volume
from gui import KomiApi, KomiController


def _controller(tmp_path: Path, opened: list[Path] | None = None) -> KomiController:
    opened = opened if opened is not None else []

    def open_folder(path: Path) -> None:
        opened.append(path)

    return KomiController(tmp_path / "settings.json", open_folder=open_folder)


def _import(controller: KomiController, paths, mode: str = "volumes") -> dict:
    state = controller.start_import(paths, mode=mode)
    assert controller.wait_for_idle(15), "Import worker did not finish"
    return state


def _ready(
    controller: KomiController,
    output: Path,
    *,
    series: str = "Berserk",
    author: str = "Kentaro Miura",
    **extra,
) -> dict:
    patch = {
        "series": series,
        "author": author,
        "output_directory": str(output),
    }
    patch.update(extra)
    return controller.update_settings(patch)


def _notices(controller: KomiController) -> list[dict]:
    return [
        event
        for event in controller.poll_events(0, controller.get_state()["version"])[
            "events"
        ]
        if event["kind"] == "notice"
    ]


def test_importing_volumes_inspects_images_makes_thumbnails_and_keeps_original_bytes(
    sample_volume: Path, tmp_path: Path
) -> None:
    controller = _controller(tmp_path)
    before = {
        path.name: sha256(path.read_bytes()).hexdigest()
        for path in sample_volume.iterdir()
    }

    started = _import(controller, [str(sample_volume)], mode="volumes")
    state = controller.get_state()

    assert started["importing"] is True
    assert state["importing"] is False
    assert state["settings"]["series"] == ""
    assert state["summary"] == {
        "volumes": 1,
        "pages": 4,
        "input_bytes": sum(
            image.byte_size for image in scan_volume(sample_volume).images
        ),
    }
    entry = state["queue"][0]
    assert entry["folder_name"] == "Tom 01"
    assert entry["pages"] == 4
    assert entry["thumbnail"].startswith("data:image/jpeg;base64,")
    thumbnail = Image.open(
        io.BytesIO(base64.b64decode(entry["thumbnail"].split(",", 1)[1]))
    )
    assert thumbnail.width <= 160 and thumbnail.height <= 224
    assert thumbnail.width > 0 and thumbnail.height > 0
    assert entry["number"] == 1 and entry["is_manual"] is False
    assert entry["title"] is None
    assert entry["status"] == "pending"
    assert {
        path.name: sha256(path.read_bytes()).hexdigest()
        for path in sample_volume.iterdir()
    } == before
    notices = _notices(controller)
    assert any("Imported 1 volume" in notice["message"] for notice in notices)


def test_series_import_auto_fills_empty_series_naturally_and_does_not_overwrite_metadata(
    make_volume, tmp_path: Path
) -> None:
    parent = tmp_path / "Berserk"
    make_volume("Tom 10", root=parent)
    make_volume("Tom 2", root=parent)
    make_volume("Tom 1", root=parent)
    controller = _controller(tmp_path)

    _import(controller, [str(parent)], mode="series")
    state = controller.get_state()
    assert state["settings"]["series"] == "Berserk"
    assert [entry["folder_name"] for entry in state["queue"]] == [
        "Tom 1",
        "Tom 2",
        "Tom 10",
    ]
    assert [entry["title"] for entry in state["queue"]] == [
        "Berserk - Tom 01",
        "Berserk - Tom 02",
        "Berserk - Tom 03",
    ]
    assert all(entry["pages"] == 3 for entry in state["queue"])

    controller.update_settings({"series": "My Custom Series"})
    second_parent = tmp_path / "Other Series"
    make_volume("Extra 2", root=second_parent)
    make_volume("Extra 1", root=second_parent)
    _import(controller, [str(second_parent)], mode="series")
    state = controller.get_state()

    assert state["settings"]["series"] == "My Custom Series"
    assert [entry["folder_name"] for entry in state["queue"][-2:]] == [
        "Extra 1",
        "Extra 2",
    ]
    assert [entry["title"] for entry in state["queue"][-2:]] == [
        "My Custom Series - Tom 04",
        "My Custom Series - Tom 05",
    ]


def test_auto_import_pauses_for_ambiguous_paths_and_can_continue_as_separate_volumes(
    tmp_path: Path, make_volume
) -> None:
    single = make_volume("Single Volume", root=tmp_path / "single")
    series = tmp_path / "Saga"
    make_volume("Part 2", root=series)
    make_volume("Part 1", root=series)
    controller = _controller(tmp_path)

    _import(controller, [str(single)], mode="auto")
    state = controller.start_import([str(series)], mode="auto")
    assert state["importing"] is False
    assert state["summary"]["volumes"] == 1
    assert state["pending_import_choice"]["paths"] == ["Saga"]
    events = controller.poll_events(0, state["version"])["events"]
    assert any(event["kind"] == "import_choice_required" for event in events)
    assert controller.is_busy() is False

    state = controller.resolve_import_choice("separate")
    assert state["pending_import_choice"] is None
    assert state["importing"] is True
    assert controller.wait_for_idle(15)
    state = controller.get_state()

    assert state["settings"]["series"] == "Saga"
    assert [entry["folder_name"] for entry in state["queue"]] == [
        "Single Volume",
        "Part 1",
        "Part 2",
    ]
    assert len(state["queue"]) == 3
    assert state["summary"]["volumes"] == 3
    assert state["validation"]["can_convert"] is False


def test_duplicate_paths_and_invalid_folders_are_rejected_without_crashing(
    sample_volume: Path, tmp_path: Path, make_image
) -> None:
    controller = _controller(tmp_path)
    _import(controller, [str(sample_volume)], mode="volumes")
    state_version = controller.get_state()["version"]

    controller.start_import(
        [str(sample_volume), str(sample_volume), str(tmp_path / "missing")],
        mode="volumes",
    )
    assert controller.wait_for_idle(10)
    state = controller.get_state()
    assert state["summary"]["volumes"] == 1
    notices = _notices(controller)
    assert any("already in the queue" in notice["message"] for notice in notices)
    assert any("Could not access" in notice["message"] for notice in notices)

    not_a_folder = tmp_path / "notes.txt"
    not_a_folder.write_text("not a folder", encoding="utf-8")
    empty_folder = tmp_path / "empty"
    empty_folder.mkdir()
    nested = tmp_path / "has chapters"
    make_image(nested / "root.jpg")
    make_image(nested / "chapter" / "001.jpg")
    _import(
        controller,
        [str(not_a_folder), str(empty_folder), str(nested)],
        mode="volumes",
    )
    state = controller.get_state()
    # Add folder now treats a directory with chapter subfolders as one volume.
    assert state["summary"]["volumes"] == 2
    nested_entry = state["queue"][-1]
    assert nested_entry["folder_name"] == "has chapters"
    assert nested_entry["pages"] == 2
    assert nested_entry["chapters"] == 1
    notices = _notices(controller)
    assert any("is not a folder" in notice["message"] for notice in notices)
    assert any(
        "contains no supported images" in notice["message"] for notice in notices
    )
    assert state["version"] >= state_version


def test_add_folder_treats_a_parent_of_image_folders_as_one_volume_with_chapters(
    make_volume, tmp_path: Path
) -> None:
    parent = tmp_path / "Berserk"
    make_volume("Tom 1", root=parent)
    controller = _controller(tmp_path)
    controller.start_import([str(parent)], mode="volumes")
    assert controller.wait_for_idle(10)

    state = controller.get_state()
    assert state["summary"]["volumes"] == 1
    entry = state["queue"][0]
    assert entry["folder_name"] == "Berserk"
    assert entry["pages"] == 3
    assert entry["chapters"] == 1


def test_queue_reorder_and_manual_numbering_use_the_shared_title_generator(
    make_volume, tmp_path: Path
) -> None:
    parent = tmp_path / "Berserk"
    for name in ("One", "Two", "Three"):
        make_volume(name, root=parent)
    controller = _controller(tmp_path)
    _import(controller, [str(parent)], mode="series")
    state = controller.update_settings({"start_volume": 5})
    ids = [entry["id"] for entry in state["queue"]]
    assert [entry["number"] for entry in state["queue"]] == [5, 6, 7]
    assert [entry["title"] for entry in state["queue"]] == [
        "Berserk - Tom 05",
        "Berserk - Tom 06",
        "Berserk - Tom 07",
    ]

    state = controller.reorder_queue(list(reversed(ids)))
    assert [entry["id"] for entry in state["queue"]] == list(reversed(ids))
    assert [entry["number"] for entry in state["queue"]] == [5, 6, 7]
    assert [entry["title"] for entry in state["queue"]] == [
        "Berserk - Tom 05",
        "Berserk - Tom 06",
        "Berserk - Tom 07",
    ]

    state = controller.set_volume_number(ids[1], 9)
    manual = next(entry for entry in state["queue"] if entry["id"] == ids[1])
    assert manual["is_manual"] is True
    assert manual["number"] == 9
    assert manual["title"] == "Berserk - Tom 09"

    state = controller.reorder_queue([ids[1], ids[2], ids[0]])
    assert [entry["number"] for entry in state["queue"]] == [9, 6, 7]
    assert [entry["title"] for entry in state["queue"]] == [
        "Berserk - Tom 09",
        "Berserk - Tom 06",
        "Berserk - Tom 07",
    ]
    assert state["queue"][0]["is_manual"] is True

    state = controller.reset_volume_numbers()
    assert [entry["number"] for entry in state["queue"]] == [5, 6, 7]
    assert all(entry["is_manual"] is False for entry in state["queue"])


def test_invalid_queue_mutations_are_rejected_without_changing_the_queue(
    make_volume, tmp_path: Path
) -> None:
    parent = tmp_path / "Berserk"
    make_volume("One", root=parent)
    make_volume("Two", root=parent)
    controller = _controller(tmp_path)
    _import(controller, [str(parent)], mode="series")
    original = controller.get_state()
    ids = [entry["id"] for entry in original["queue"]]

    controller.reorder_queue([ids[0]])
    controller.reorder_queue([ids[0], ids[0]])
    controller.set_volume_number(ids[0], 0)
    controller.set_volume_number(ids[0], "not a number")
    controller.remove_volume("missing")

    state = controller.get_state()
    assert [entry["id"] for entry in state["queue"]] == ids
    assert [entry["number"] for entry in state["queue"]] == [1, 2]
    assert any(
        "order request was not valid" in n["message"] for n in _notices(controller)
    )
    assert any("positive whole numbers" in n["message"] for n in _notices(controller))


def test_settings_validation_title_preview_template_errors_and_output_paths(
    make_volume, tmp_path: Path
) -> None:
    parent = tmp_path / "Berserk"
    make_volume("One", root=parent)
    make_volume("Two", root=parent)
    controller = _controller(tmp_path)
    _import(controller, [str(parent)], mode="series")
    output = tmp_path / "out"

    state = _ready(
        controller, output, start_volume=5, title_template="{series} #{volume}"
    )
    assert state["validation"]["can_convert"] is True
    assert state["validation"]["title_preview"] == "Berserk #5"
    assert [entry["title"] for entry in state["queue"]] == ["Berserk #5", "Berserk #6"]

    state = controller.update_settings({"title_template": "{publisher}"})
    assert state["validation"]["can_convert"] is False
    assert state["validation"]["title_template_error"] is not None
    assert state["validation"]["title_preview"] is None
    assert state["validation"]["title_preview_error"] is not None
    assert all(entry["title"] is None for entry in state["queue"])

    state = controller.update_settings({"title_template": "{series} Vol. {volume:02}"})
    assert state["validation"]["can_convert"] is True
    assert state["validation"]["title_preview"] == "Berserk Vol. 05"
    state = controller.update_settings({"series": "", "author": ""})
    assert state["validation"]["series_error"] is not None
    assert state["validation"]["author_error"] is not None
    assert state["validation"]["can_convert"] is False
    state = controller.update_settings({"series": "Berserk", "author": "Kentaro Miura"})

    state = controller.update_settings({"output_directory": ""})
    assert state["validation"]["output_directory_error"] is not None
    not_a_folder = tmp_path / "file.txt"
    not_a_folder.write_text("x", encoding="utf-8")
    state = controller.update_settings({"output_directory": str(not_a_folder)})
    assert state["validation"]["output_directory_error"] is not None
    state = controller.update_settings({"output_directory": str(output)})
    assert state["validation"]["output_directory_error"] is None
    assert state["validation"]["can_convert"] is True


def test_invalid_settings_values_are_rejected_and_valid_changes_are_persisted(
    tmp_path: Path, make_volume
) -> None:
    controller = _controller(tmp_path)
    original = controller.get_state()
    controller.update_settings({"theme": "neon"})
    controller.update_settings({"verify": "yes"})
    controller.update_settings({"unknown": True})
    controller.update_settings("not a dictionary")  # type: ignore[arg-type]
    state = controller.get_state()
    assert state["settings"] == original["settings"]
    assert len(_notices(controller)) >= 4

    controller.update_settings(
        {
            "theme": "light",
            "verify": True,
            "open_output_after": True,
            "output_format": "cbz",
            "direction": "ltr",
            "language": "ja",
            "title_template": "{series} #{volume}",
        }
    )
    saved = gui.load_preferences(tmp_path / "settings.json")[0]
    assert saved.theme == "light"
    assert saved.verify is True
    assert saved.open_output_after is True
    assert saved.output_format == "cbz"
    assert saved.direction == "ltr"
    assert saved.language == "ja"
    assert saved.title_template == "{series} #{volume}"

    reloaded = _controller(tmp_path).get_state()
    assert reloaded["settings"]["theme"] == "light"
    assert reloaded["settings"]["verify"] is True
    assert reloaded["settings"]["series"] == ""
    assert reloaded["queue"] == []


def test_output_filename_collisions_block_conversion_before_any_work(
    make_volume, tmp_path: Path
) -> None:
    parent = tmp_path / "Berserk"
    make_volume("One", root=parent)
    make_volume("Two", root=parent)
    controller = _controller(tmp_path)
    _import(controller, [str(parent)], mode="series")
    state = _ready(controller, tmp_path / "out", title_template="{series}")

    validation = state["validation"]
    assert validation["can_convert"] is False
    assert len(validation["filename_conflicts"]) == 1
    assert len(validation["filename_conflicts"][0]["ids"]) == 2
    assert any(
        "duplicate output filenames" in reason.lower()
        for reason in validation["blocking"]
    )
    state = controller.start_conversion(None)
    assert state["converting"] is False
    assert not (tmp_path / "out").exists()


def test_existing_outputs_require_an_explicit_skip_or_replace_choice(
    make_volume, tmp_path: Path
) -> None:
    parent = tmp_path / "Berserk"
    make_volume("One", root=parent)
    make_volume("Two", root=parent)
    controller = _controller(tmp_path)
    _import(controller, [str(parent)], mode="series")
    output = tmp_path / "out"
    state = _ready(controller, output, output_format="cbz")
    first, second = state["queue"]
    existing = output / first["filename"]
    existing.parent.mkdir(parents=True)
    existing.write_bytes(b"existing output that must survive")
    state = controller.get_state()
    assert [item["id"] for item in state["validation"]["existing_outputs"]] == [
        first["id"]
    ]
    assert state["validation"]["can_convert"] is True

    state = controller.start_conversion(None)
    assert state["converting"] is False
    assert existing.read_bytes() == b"existing output that must survive"
    assert any("already exist" in notice["message"] for notice in _notices(controller))

    controller.start_conversion("skip_existing")
    assert controller.wait_for_idle(20)
    state = controller.get_state()
    assert state["queue"][0]["status"] == "skipped"
    assert state["queue"][1]["status"] == "completed"
    assert state["report"]["converted"] == 1
    assert state["report"]["skipped"] == 1
    assert existing.read_bytes() == b"existing output that must survive"
    assert (output / second["filename"]).is_file()

    controller.start_conversion("replace_existing")
    assert controller.wait_for_idle(20)
    state = controller.get_state()
    assert [entry["status"] for entry in state["queue"]] == ["completed", "completed"]
    assert state["report"]["converted"] == 2 and state["report"]["skipped"] == 0
    assert existing.read_bytes() != b"existing output that must survive"
    with zipfile.ZipFile(existing) as archive:
        assert archive.testzip() is None
    assert [path for path in output.iterdir() if path.name.endswith(".tmp")] == []


@pytest.mark.parametrize("output_format", ["kepub", "cbz"])
def test_gui_conversion_runs_the_real_engine_and_reports_progress(
    make_volume, tmp_path: Path, output_format: str
) -> None:
    parent = tmp_path / "Berserk"
    make_volume("One", root=parent)
    make_volume("Two", root=parent)
    controller = _controller(tmp_path)
    _import(controller, [str(parent)], mode="series")
    output = tmp_path / "out"
    _ready(
        controller,
        output,
        verify=True,
        output_format=output_format,
        direction="ltr",
    )
    before_version = controller.get_state()["version"]

    started = controller.start_conversion(None)
    assert started["converting"] is True
    assert started["cancelling"] is False
    assert controller.wait_for_idle(25)
    state = controller.get_state()

    assert state["converting"] is False
    assert [entry["status"] for entry in state["queue"]] == ["completed", "completed"]
    assert state["report"]["outcome"] == "completed"
    assert state["report"]["converted"] == 2
    assert state["report"]["failed"] == 0
    assert state["report"]["skipped"] == 0
    assert state["report"]["total_output_bytes"] == sum(
        (output / entry["filename"]).stat().st_size for entry in state["queue"]
    )
    assert state["report"]["total_seconds"] >= 0
    assert state["report"]["output_directory"] == str(output.resolve())
    assert state["version"] > before_version
    assert len(list(output.iterdir())) == 2
    assert not list(output.glob("*.tmp"))
    names = sorted(path.name for path in output.iterdir())
    expected_names = [
        "Berserk - Tom 01." + ("kepub.epub" if output_format == "kepub" else "cbz"),
        "Berserk - Tom 02." + ("kepub.epub" if output_format == "kepub" else "cbz"),
    ]
    assert names == sorted(expected_names)
    if output_format == "cbz":
        for entry in state["queue"]:
            validate_cbz(
                output / entry["filename"], scan_volume(Path(entry["directory"]))
            )
    else:
        for entry in state["queue"]:
            with zipfile.ZipFile(output / entry["filename"]) as archive:
                assert archive.testzip() is None
                assert archive.read("mimetype") == b"application/epub+zip"

    response = controller.poll_events(0, before_version)
    progress = [event for event in response["events"] if event["kind"] == "progress"]
    assert progress
    assert {event["volume_index"] for event in progress} == {1, 2}
    assert {event["volume_total"] for event in progress} == {2}
    assert {event["volume_id"] for event in progress} == {
        entry["id"] for entry in state["queue"]
    }
    assert progress[0]["stage"] == "starting"
    stages = {event["stage"] for event in progress}
    assert stages >= {"converting", "verifying", "completed"}
    overall = [event["overall_percent"] for event in progress]
    assert overall == sorted(overall)
    assert max(overall) == 100
    assert response["state"]["version"] == state["version"]


def test_conversion_continues_after_a_volume_fails_and_exposes_its_error(
    make_volume, tmp_path: Path
) -> None:
    parent = tmp_path / "Berserk"
    first = make_volume("One", root=parent)
    make_volume("Two", root=parent)
    controller = _controller(tmp_path)
    _import(controller, [str(parent)], mode="series")
    # Change the source after import: conversion must fail for this volume only.
    for image in first.iterdir():
        image.write_bytes(b"corrupt after import")
    output = tmp_path / "out"
    _ready(controller, output)

    controller.start_conversion(None)
    assert controller.wait_for_idle(20)
    state = controller.get_state()

    assert [entry["status"] for entry in state["queue"]] == ["failed", "completed"]
    assert state["report"]["converted"] == 1
    assert state["report"]["failed"] == 1
    assert state["queue"][0]["message"]
    assert not (output / state["queue"][0]["filename"]).exists()
    assert (output / state["queue"][1]["filename"]).is_file()


def test_cancel_after_a_completed_volume_cancels_remaining_work_and_keeps_finished_output(
    make_volume, tmp_path: Path, monkeypatch
) -> None:
    parent = tmp_path / "Berserk"
    make_volume("One", root=parent)
    make_volume("Two", root=parent)
    make_volume("Three", root=parent)
    controller = _controller(tmp_path)
    _import(controller, [str(parent)], mode="series")
    output = tmp_path / "out"
    _ready(controller, output)
    real_convert = gui.convert
    calls = {"count": 0}

    def convert_then_request_cancel(options, progress=None, cancel=None):
        calls["count"] += 1
        if calls["count"] == 1:

            def wrapped_progress(event: ProgressEvent):
                if progress is not None:
                    progress(event)
                if event.stage is ProgressStage.COMPLETED and cancel is not None:
                    cancel.set()

            return real_convert(options, progress=wrapped_progress, cancel=cancel)
        return real_convert(options, progress=progress, cancel=cancel)

    monkeypatch.setattr(gui, "convert", convert_then_request_cancel)
    controller.start_conversion(None)
    assert controller.wait_for_idle(20)
    state = controller.get_state()

    assert calls["count"] == 1
    assert [entry["status"] for entry in state["queue"]] == [
        "completed",
        "cancelled",
        "cancelled",
    ]
    assert state["report"]["outcome"] == "cancelled"
    assert state["report"]["converted"] == 1
    assert state["report"]["cancelled"] == 2
    assert (output / state["queue"][0]["filename"]).is_file()
    assert not (output / state["queue"][1]["filename"]).exists()
    assert not list(output.glob("*.tmp"))


def test_duplicate_conversion_requests_are_rejected_and_queue_changes_are_locked(
    make_volume, tmp_path: Path, monkeypatch
) -> None:
    parent = tmp_path / "Berserk"
    make_volume("One", root=parent)
    controller = _controller(tmp_path)
    _import(controller, [str(parent)], mode="series")
    output = tmp_path / "out"
    _ready(controller, output)
    real_convert = gui.convert
    entered = threading.Event()
    release = threading.Event()
    calls = {"count": 0}

    def blocking_convert(options, progress=None, cancel=None):
        calls["count"] += 1
        entered.set()
        release.wait(5)
        return real_convert(options, progress=progress, cancel=cancel)

    monkeypatch.setattr(gui, "convert", blocking_convert)
    controller.start_conversion(None)
    assert entered.wait(5)
    second = controller.start_conversion(None)
    assert second["converting"] is True
    assert calls["count"] == 1
    assert controller.get_state()["queue"][0]["status"] == "converting"

    original_series = controller.get_state()["settings"]["series"]
    after = controller.update_settings({"series": "Changed mid-run"})
    assert after["settings"]["series"] == original_series
    after = controller.update_settings({"theme": "light"})
    assert after["settings"]["theme"] == "light"
    entry_id = after["queue"][0]["id"]
    controller.remove_volume(entry_id)
    controller.clear_queue()
    controller.reorder_queue([entry_id])
    assert len(controller.get_state()["queue"]) == 1

    release.set()
    assert controller.wait_for_idle(10)
    assert controller.get_state()["report"]["converted"] == 1
    assert calls["count"] == 1


def test_close_confirmation_waits_for_cancellation_and_destroys_the_window(
    make_volume, tmp_path: Path, monkeypatch
) -> None:
    parent = tmp_path / "Berserk"
    make_volume("One", root=parent)
    controller = _controller(tmp_path)
    _import(controller, [str(parent)], mode="series")
    _ready(controller, tmp_path / "out")
    entered = threading.Event()

    def cooperative_convert(options, progress=None, cancel=None):
        entered.set()
        while cancel is not None and not cancel.is_set():
            time.sleep(0.005)
        raise ConversionCancelled("stopped for shutdown")

    monkeypatch.setattr(gui, "convert", cooperative_convert)
    controller.start_conversion(None)
    assert entered.wait(5)
    controller.request_close_confirmation()
    events = controller.poll_events(0, 0)["events"]
    assert any(event["kind"] == "close_requested" for event in events)

    class FakeWindow:
        destroyed = False

        def destroy(self) -> None:
            self.destroyed = True

    api = KomiApi(controller)
    fake_window = FakeWindow()
    api._bind_window(fake_window)
    assert api.confirm_exit() is True
    assert fake_window.destroyed is True
    assert controller.is_busy() is False
    state = controller.get_state()
    assert state["queue"][0]["status"] == "cancelled"
    assert state["report"]["outcome"] == "cancelled"
    assert not list((tmp_path / "out").glob("*.tmp"))


def test_native_drop_handler_accepts_only_actual_pywebview_paths(
    make_volume, tmp_path: Path
) -> None:
    parent = tmp_path / "Dropped Series"
    make_volume("Vol 2", root=parent)
    make_volume("Vol 1", root=parent)
    controller = _controller(tmp_path)
    api = KomiApi(controller)

    api._on_native_drop(
        {
            "dataTransfer": {
                "files": [
                    {"pywebviewFullPath": str(parent)},
                    {"name": "a file without a native path"},
                ]
            }
        }
    )
    pending = controller.get_state()
    assert pending["importing"] is False
    assert pending["pending_import_choice"]["paths"] == ["Dropped Series"]
    assert pending["queue"] == []
    assert any(
        event["kind"] == "import_choice_required"
        for event in controller.poll_events(0, pending["version"])["events"]
    )
    api.resolve_import_choice("separate")
    assert controller.wait_for_idle(15)
    state = controller.get_state()
    assert state["settings"]["series"] == "Dropped Series"
    assert [entry["folder_name"] for entry in state["queue"]] == ["Vol 1", "Vol 2"]

    api._on_native_drop({"dataTransfer": {"files": [{"name": "no path"}]}})
    assert any(
        "could not read the dropped folder paths" in n["message"]
        for n in _notices(controller)
    )
    api._on_native_drop({"dataTransfer": {"files": []}})


def test_file_dialog_api_starts_imports_and_exposes_only_the_small_public_surface(
    sample_volume: Path, tmp_path: Path
) -> None:
    controller = _controller(tmp_path)
    api = KomiApi(controller)
    public_methods = {
        name
        for name in dir(api)
        if not name.startswith("_") and callable(getattr(api, name))
    }
    assert public_methods == {
        "get_state",
        "poll_events",
        "choose_volumes",
        "choose_series",
        "choose_output_directory",
        "update_settings",
        "reorder_queue",
        "remove_volume",
        "clear_queue",
        "set_volume_number",
        "reset_volume_numbers",
        "resolve_import_choice",
        "get_volume_editor",
        "get_editor_thumbnail",
        "preview_processing",
        "apply_volume_editor",
        "copy_processing_settings",
        "start_conversion",
        "cancel_conversion",
        "open_output_folder",
        "confirm_exit",
    }
    calls = []

    class FakeWindow:
        def create_file_dialog(self, dialog_type, **kwargs):
            calls.append((dialog_type, kwargs))
            if len(calls) == 1:
                return (str(sample_volume),)
            if len(calls) == 2:
                return None
            return (str(tmp_path / "chosen output"),)

    api._bind_window(FakeWindow())
    state = api.choose_volumes()
    assert state["importing"] is True
    assert controller.wait_for_idle(10)
    assert controller.get_state()["summary"]["volumes"] == 1
    assert calls[0][1]["allow_multiple"] is True

    state = api.choose_series()
    assert state["importing"] is False
    assert calls[1][1]["allow_multiple"] is False
    state = api.choose_output_directory()
    assert Path(state["settings"]["output_directory"]) == tmp_path / "chosen output"
    assert state["validation"]["output_directory_error"] is None


def test_open_output_folder_uses_the_stored_directory_not_a_frontend_path(
    sample_volume: Path, tmp_path: Path
) -> None:
    opened: list[Path] = []
    controller = _controller(tmp_path, opened)
    _import(controller, [str(sample_volume)], mode="volumes")
    output = tmp_path / "out"
    _ready(controller, output)

    controller.open_output_folder()
    assert opened == []
    assert any("does not exist yet" in n["message"] for n in _notices(controller))

    output.mkdir()
    controller.open_output_folder()
    assert opened == [output.resolve()]

    # The API method takes no path argument at all.
    assert not any(
        "path" in name.lower() for name in dir(KomiApi) if not name.startswith("_")
    )


def test_open_output_after_success_preference_opens_the_completed_folder(
    sample_volume: Path, tmp_path: Path
) -> None:
    opened: list[Path] = []
    controller = _controller(tmp_path, opened)
    _import(controller, [str(sample_volume)], mode="volumes")
    output = tmp_path / "out"
    _ready(controller, output, open_output_after=True)

    controller.start_conversion(None)
    assert controller.wait_for_idle(15)

    assert controller.get_state()["report"]["converted"] == 1
    assert opened == [output.resolve()]


def test_launcher_loads_local_file_uri_without_an_http_server(
    monkeypatch,
) -> None:
    class FakeController:
        def __init__(self, *_args, **_kwargs) -> None:
            pass

        def get_state(self) -> dict:
            return {"settings": {"theme": "dark"}}

        def is_busy(self) -> bool:
            return False

        def request_close_confirmation(self) -> None:
            pass

    class FakeEvent:
        def __iadd__(self, handler):
            self.handler = handler
            return self

    class FakeWindow:
        def __init__(self) -> None:
            self.events = SimpleNamespace(closing=FakeEvent())
            self.dom = SimpleNamespace()

    calls: dict = {}
    fake_window = FakeWindow()

    def create_window(title, **kwargs):
        calls["create"] = {"title": title, **kwargs}
        return fake_window

    def start(**kwargs):
        calls["start"] = kwargs

    monkeypatch.setattr(gui, "KomiController", FakeController)
    monkeypatch.setattr(webview, "create_window", create_window)
    monkeypatch.setattr(webview, "start", start)
    for key in (
        "ALLOW_FILE_URLS",
        "OPEN_EXTERNAL_LINKS_IN_BROWSER",
        "OPEN_DEVTOOLS_IN_DEBUG",
    ):
        monkeypatch.setitem(webview.settings, key, webview.settings[key])

    assert gui.launch_gui(debug=False) == 0

    created = calls["create"]
    assert created["title"] == "Komi"
    assert created["url"] == gui.UI_INDEX.as_uri()
    assert created["url"].startswith("file://")
    assert "html" not in created
    assert created["width"] == 1200
    assert created["height"] == 780
    assert created["min_size"] == (900, 600)
    assert created["resizable"] is True
    assert calls["start"]["http_server"] is False
    assert calls["start"]["private_mode"] is True
    assert calls["start"]["debug"] is False
    assert calls["start"]["gui"] == (
        "edgechromium" if sys.platform == "win32" else None
    )
    assert webview.settings["ALLOW_FILE_URLS"] is True
    assert webview.settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"] is False
