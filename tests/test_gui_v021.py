"""Backend tests for v0.2.1 import intent, chapters, and compression copying."""

from __future__ import annotations

from pathlib import Path
from xml.etree import ElementTree
from zipfile import ZipFile

from core.processing import ProcessingSettings
from gui import KomiController
from core.scanner import scan_volume


def _controller(tmp_path: Path) -> KomiController:
    return KomiController(tmp_path / "settings.json", open_folder=lambda _path: None)


def _import(controller: KomiController, paths, mode: str = "volumes") -> dict:
    controller.start_import(paths, mode=mode)
    assert controller.wait_for_idle(20), "Import worker did not finish"
    return controller.get_state()


def _ready(controller: KomiController, output: Path, **extra) -> dict:
    settings = {
        "series": "Berserk",
        "author": "Komi",
        "language": "pl",
        "output_directory": str(output),
    }
    settings.update(extra)
    return controller.update_settings(settings)


def _notices(controller: KomiController) -> list[dict]:
    state = controller.get_state()
    events = controller.poll_events(0, state["version"])["events"]
    return [event for event in events if event["kind"] == "notice"]


def _editor_payload(**overrides) -> dict:
    payload = {
        "page_order": [0, 1, 2],
        "excluded": [],
        "cover": None,
        "processing": ProcessingSettings().to_dict(),
    }
    payload.update(overrides)
    return payload


def _chapter_only_volume(tmp_path: Path, make_image) -> Path:
    volume = tmp_path / "Berserk Vol 36"
    make_image(volume / "361" / "001.jpg", size=(100, 150))
    make_image(volume / "361" / "002.jpg", size=(100, 150))
    make_image(volume / "362" / "001.jpg", size=(100, 150))
    make_image(volume / "362" / "002.jpg", size=(100, 150))
    make_image(volume / "363" / "001.jpg", size=(100, 150))
    make_image(volume / "363" / "002.jpg", size=(100, 150))
    (volume / "empty chapter").mkdir()
    return volume


def _chaptered_volume(tmp_path: Path, make_image) -> Path:
    volume = _chapter_only_volume(tmp_path, make_image)
    make_image(volume / "cover.jpg", size=(140, 200))
    return volume


def test_add_folder_with_chapters_is_one_volume_with_editor_metadata_and_no_prompt(
    tmp_path: Path, make_image
) -> None:
    volume = _chaptered_volume(tmp_path, make_image)
    controller = _controller(tmp_path)

    state = controller.start_import([str(volume)], mode="volumes")

    assert state["pending_import_choice"] is None
    assert state["importing"] is True
    assert controller.wait_for_idle(15)
    state = controller.get_state()
    assert state["summary"]["volumes"] == 1
    row = state["queue"][0]
    assert row["folder_name"] == "Berserk Vol 36"
    assert row["pages"] == 7 and row["chapters"] == 3
    editor = controller.get_volume_editor(row["id"])["editor"]
    assert [page["chapter"] for page in editor["pages"]] == [
        None,
        "361",
        "361",
        "362",
        "362",
        "363",
        "363",
    ]
    assert [page["format"] for page in editor["pages"]] == ["JPEG"] * 7
    assert editor["processing"]["compression_mode"] == "lossless"
    assert editor["defaults"]["jpeg_quality"] == 95
    # Preview and thumbnail work for a page in a chapter.
    assert controller.get_editor_thumbnail(row["id"], 3)["ok"] is True
    preview = controller.preview_processing(
        row["id"], 3, ProcessingSettings(brightness=1.04).to_dict()
    )
    assert preview["ok"] is True


def test_import_series_on_chaptered_volume_treats_immediate_chapters_as_volumes(
    tmp_path: Path, make_image
) -> None:
    volume = _chapter_only_volume(tmp_path, make_image)
    controller = _controller(tmp_path)

    state = controller.start_import([str(volume)], mode="series")

    assert state["pending_import_choice"] is None
    assert state["importing"] is True
    assert controller.wait_for_idle(15)
    state = controller.get_state()
    assert [row["folder_name"] for row in state["queue"]] == ["361", "362", "363"]
    assert [row["pages"] for row in state["queue"]] == [2, 2, 2]
    assert state["settings"]["series"] == "Berserk Vol 36"
    assert any(
        "contains no supported images" in n["message"].lower()
        for n in _notices(controller)
    )


def test_ambiguous_auto_drop_can_be_resolved_as_one_chaptered_volume(
    tmp_path: Path, make_image
) -> None:
    volume = _chapter_only_volume(tmp_path, make_image)
    controller = _controller(tmp_path)

    state = controller.start_import([str(volume)], mode="auto")

    assert state["importing"] is False
    assert state["queue"] == []
    assert state["pending_import_choice"]["paths"] == ["Berserk Vol 36"]
    assert state["pending_import_choice"]["full_paths"] == [str(volume)]
    events = controller.poll_events(0, state["version"])["events"]
    assert any(event["kind"] == "import_choice_required" for event in events)
    blocked = controller.start_conversion(None)
    assert blocked["converting"] is False
    assert any("import choice" in n["message"].lower() for n in _notices(controller))

    state = controller.resolve_import_choice("chapters")

    assert state["pending_import_choice"] is None
    assert state["importing"] is True
    assert controller.wait_for_idle(15)
    state = controller.get_state()
    assert len(state["queue"]) == 1
    assert state["queue"][0]["folder_name"] == "Berserk Vol 36"
    assert state["queue"][0]["pages"] == 6 and state["queue"][0]["chapters"] == 3


def test_ambiguous_auto_drop_can_be_resolved_as_separate_volumes(
    tmp_path: Path, make_image
) -> None:
    volume = _chapter_only_volume(tmp_path, make_image)
    controller = _controller(tmp_path)
    state = controller.start_import([str(volume)], mode="auto")
    assert state["pending_import_choice"] is not None

    state = controller.resolve_import_choice("separate")

    assert state["importing"] is True
    assert controller.wait_for_idle(15)
    state = controller.get_state()
    assert [row["folder_name"] for row in state["queue"]] == ["361", "362", "363"]
    assert [row["pages"] for row in state["queue"]] == [2, 2, 2]
    assert state["settings"]["series"] == "Berserk Vol 36"


def test_import_choice_validation_cancel_and_expiry(tmp_path: Path, make_image) -> None:
    volume = _chapter_only_volume(tmp_path, make_image)
    controller = _controller(tmp_path)
    state = controller.start_import([str(volume)], mode="auto")
    assert state["pending_import_choice"] is not None

    invalid = controller.resolve_import_choice("not-a-choice")
    assert invalid["pending_import_choice"] is not None
    assert any("not valid" in n["message"].lower() for n in _notices(controller))
    again = controller.start_import([str(volume)], mode="volumes")
    assert again["pending_import_choice"] is not None
    assert again["importing"] is False
    assert any("import choice" in n["message"].lower() for n in _notices(controller))

    cancelled = controller.resolve_import_choice("cancel")
    assert cancelled["pending_import_choice"] is None
    assert cancelled["importing"] is False
    assert cancelled["queue"] == []
    assert any("Import cancelled" in n["message"] for n in _notices(controller))

    expired = controller.resolve_import_choice("chapters")
    assert expired["importing"] is False
    assert any(
        "no longer available" in n["message"].lower() for n in _notices(controller)
    )


def test_copy_processing_settings_includes_compression_mode_format_and_quality(
    tmp_path: Path, make_volume
) -> None:
    root = tmp_path / "Compression Copy"
    make_volume("01", root=root, pages=3)
    make_volume("02", root=root, pages=3)
    controller = _controller(tmp_path)
    _import(controller, [str(root)], mode="series")
    ids = [row["id"] for row in controller.get_state()["queue"]]
    source_settings = ProcessingSettings(
        compression_mode="custom",
        custom_format="jpeg",
        jpeg_quality=77,
        brightness=1.05,
    )
    payload = {
        "page_order": [0, 1, 2],
        "excluded": [],
        "cover": None,
        "processing": source_settings.to_dict(),
    }
    assert controller.apply_volume_editor(ids[0], payload)["ok"] is True
    source_state = controller.get_state()["queue"][0]
    assert source_state["has_custom_processing"] is True
    assert source_state["processing_lossy"] is True
    assert source_state["compression_mode"] == "custom"

    copied = controller.copy_processing_settings(ids[0], [ids[1]])

    target = copied["queue"][1]
    assert target["has_custom_processing"] is True
    assert target["processing_lossy"] is True
    assert (
        controller.get_volume_editor(ids[1])["editor"]["processing"]
        == source_settings.to_dict()
    )
    assert controller.get_volume_editor(ids[1])["editor"]["page_order"] == [0, 1, 2]

    # Compression-only settings are copied and indicated, but do not activate
    # pixel processing or claim that files will be lossy.
    smart_only = ProcessingSettings(
        compression_mode="smart", custom_format="jpeg", jpeg_quality=65
    )
    assert (
        controller.apply_volume_editor(
            ids[0],
            {
                "page_order": [0, 1, 2],
                "excluded": [],
                "cover": None,
                "processing": smart_only.to_dict(),
            },
        )["ok"]
        is True
    )
    state = controller.copy_processing_settings(ids[0])
    for index in (0, 1):
        row = state["queue"][index]
        assert row["has_custom_processing"] is True
        assert row["compression_mode"] == "smart"
        assert row["processing_lossy"] is False
        assert (
            controller.get_volume_editor(ids[index])["editor"]["processing"]
            == smart_only.to_dict()
        )


def test_editor_reorder_exclusion_and_compression_drive_kepub_chapter_navigation(
    tmp_path: Path, make_image
) -> None:
    volume = _chaptered_volume(tmp_path, make_image)
    scanned = scan_volume(volume)
    before = {image.source: image.source.read_bytes() for image in scanned.images}
    controller = _controller(tmp_path)
    _import(controller, [str(volume)], mode="volumes")
    entry = controller.get_state()["queue"][0]
    entry_id = entry["id"]
    output = tmp_path / "out"
    _ready(controller, output)
    processing = ProcessingSettings(
        compression_mode="smart", custom_format="jpeg", jpeg_quality=65, brightness=1.06
    )
    payload = {
        "page_order": [3, 1, 5, 2, 4, 0, 6],
        "excluded": [1, 2, 4, 6],
        "cover": 0,
        "processing": processing.to_dict(),
    }
    applied = controller.apply_volume_editor(entry_id, payload)
    assert applied["ok"] is True
    row = applied["state"]["queue"][0]
    assert row["included_pages"] == 3 and row["excluded_pages"] == 4
    assert row["processing_lossy"] is True
    assert row["effective_cover_page"] == 1

    state = controller.start_conversion()
    assert state["converting"] is True
    assert controller.wait_for_idle(30)
    state = controller.get_state()
    assert state["report"]["converted"] == 1
    path = output / "Berserk - Tom 01.kepub.epub"
    with ZipFile(path) as archive:
        names = archive.namelist()
        images = [name for name in names if name.startswith("OEBPS/images/")]
        pages = [name for name in names if name.startswith("OEBPS/pages/")]
        assert len(images) == len(pages) == 3
        assert all(name.endswith(".jpg") for name in images)
        nav = ElementTree.fromstring(archive.read("OEBPS/nav.xhtml"))
        xhtml = "http://www.w3.org/1999/xhtml"
        links = [(a.get("href"), a.text) for a in nav.findall(f".//{{{xhtml}}}a")]
        assert links == [
            ("pages/page_0001.xhtml", "Rozdział 362"),
            ("pages/page_0002.xhtml", "Rozdział 363"),
            ("pages/page_0003.xhtml", "Strona 3"),
        ]
        package = ElementTree.fromstring(archive.read("OEBPS/content.opf"))
        namespace = {"o": "http://www.idpf.org/2007/opf"}
        cover = [
            item.get("id")
            for item in package.findall("o:manifest/o:item", namespace)
            if "cover-image" in (item.get("properties") or "").split()
        ]
        assert cover == ["image-0003"]
        # The excluded chapter pages and direct image do not become extra files.
        assert not any(
            "chapter" in name.lower() or "separator" in name.lower() for name in names
        )
    assert all(
        image.source.read_bytes() == before[image.source] for image in scanned.images
    )
