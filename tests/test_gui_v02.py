"""Backend regression tests for the v0.2 volume editor, copying, and localization."""

from __future__ import annotations

import base64
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
from xml.etree import ElementTree
from zipfile import ZipFile

import pytest
from PIL import Image

from core.processing import (
    ProcessingSettings,
    apply_processing,
    encode_processed_image,
)
from core.scanner import scan_volume
from gui import KomiController


def _controller(tmp_path: Path) -> KomiController:
    return KomiController(tmp_path / "settings.json", open_folder=lambda _path: None)


def _import(controller: KomiController, paths, mode: str = "volumes") -> dict:
    controller.start_import(paths, mode=mode)
    assert controller.wait_for_idle(20), "Import worker did not finish"
    return controller.get_state()


def _ready(controller: KomiController, output: Path, **extra) -> dict:
    settings = {
        "series": "Berserk",
        "author": "Kentaro Miura",
        "output_directory": str(output),
    }
    settings.update(extra)
    return controller.update_settings(settings)


def _notices(controller: KomiController) -> list[dict]:
    state = controller.get_state()
    events = controller.poll_events(0, state["version"])["events"]
    return [event for event in events if event["kind"] == "notice"]


def _decode_data_url(value: str) -> Image.Image:
    prefix, encoded = value.split(",", 1)
    assert prefix.startswith("data:image/")
    image = Image.open(BytesIO(base64.b64decode(encoded)))
    image.load()
    return image


def _hash_files(directory: Path) -> dict[str, str]:
    return {
        path.name: sha256(path.read_bytes()).hexdigest()
        for path in sorted(directory.iterdir())
        if path.is_file()
    }


def _editor_payload(**overrides) -> dict:
    payload = {
        "page_order": [0, 1, 2, 3],
        "excluded": [],
        "cover": None,
        "processing": ProcessingSettings().to_dict(),
    }
    payload.update(overrides)
    return payload


def _png_bytes(image: Image.Image) -> bytes:
    return encode_processed_image(image, ProcessingSettings(), "PNG").data


def test_editor_payload_is_lazy_and_thumbnails_are_requested_on_demand(
    sample_volume: Path, tmp_path: Path, make_image
) -> None:
    controller = _controller(tmp_path)
    _import(controller, [str(sample_volume)])
    entry_id = controller.get_state()["queue"][0]["id"]
    before = _hash_files(sample_volume)

    result = controller.get_volume_editor(entry_id)

    assert result["ok"] is True
    payload = result["editor"]
    assert payload["volume_id"] == entry_id
    assert payload["folder_name"] == "Tom 01"
    assert len(payload["pages"]) == 4
    assert [page["index"] for page in payload["pages"]] == [0, 1, 2, 3]
    assert all("thumbnail" not in page for page in payload["pages"])
    assert payload["page_order"] == [0, 1, 2, 3]
    assert payload["excluded"] == []
    assert payload["cover"] is None
    assert payload["effective_cover"] == 0
    assert payload["processing"] == ProcessingSettings().to_dict()
    assert payload["defaults"] == ProcessingSettings().to_dict()
    assert payload["is_kepub"] is True
    assert payload["output_format"] == "kepub"

    thumbnail = controller.get_editor_thumbnail(entry_id, 1)
    assert thumbnail["ok"] is True
    assert thumbnail["thumbnail"].startswith("data:image/jpeg;base64,")
    decoded = _decode_data_url(thumbnail["thumbnail"])
    assert 0 < decoded.width <= 112 and 0 < decoded.height <= 160
    decoded.close()
    assert _hash_files(sample_volume) == before

    bad_page = controller.get_editor_thumbnail(entry_id, 99)
    assert bad_page["ok"] is False and bad_page["error"]
    assert controller.get_editor_thumbnail(entry_id, True)["ok"] is False

    controller.update_settings({"output_format": "cbz"})
    assert controller.get_volume_editor(entry_id)["editor"]["is_kepub"] is False

    controller.remove_volume(entry_id)
    missing = controller.get_volume_editor(entry_id)
    assert missing["ok"] is False
    assert controller.get_editor_thumbnail(entry_id, 0)["ok"] is False


def test_preview_processes_only_the_selected_page_without_saving_settings(
    sample_volume: Path, tmp_path: Path
) -> None:
    controller = _controller(tmp_path)
    _import(controller, [str(sample_volume)])
    entry_id = controller.get_state()["queue"][0]["id"]
    before = _hash_files(sample_volume)
    scanned = scan_volume(sample_volume)
    settings = ProcessingSettings(
        auto_crop=True,
        auto_crop_tolerance=8,
        auto_crop_safety=2,
        crop_bottom=4.0,
        brightness=1.06,
        gamma=1.2,
        grayscale=True,
        output_margin=1.0,
    )

    result = controller.preview_processing(entry_id, 2, settings.to_dict())

    assert result["ok"] is True
    assert result["processing_enabled"] is True
    original = _decode_data_url(result["original"]["image"])
    processed = _decode_data_url(result["processed"]["image"])
    try:
        with Image.open(scanned.images[2].source) as source:
            source.load()
            expected = apply_processing(source, settings)
            source_size = source.size
            original_pixels = source.convert(original.mode).tobytes()
        try:
            assert (original.width, original.height) == source_size
            assert original.tobytes() == original_pixels
            assert processed.size == expected.size
            assert processed.mode == expected.mode
            assert processed.tobytes() == expected.tobytes()
            assert result["processed"]["width"] == expected.width
            assert result["processed"]["height"] == expected.height
            assert result["processed"]["preview_width"] == expected.width
        finally:
            expected.close()
    finally:
        original.close()
        processed.close()

    state = controller.get_state()
    assert state["queue"][0]["has_custom_processing"] is False
    assert state["queue"][0]["has_page_edits"] is False
    assert _hash_files(sample_volume) == before
    assert (
        controller.get_volume_editor(entry_id)["editor"]["processing"]
        == ProcessingSettings().to_dict()
    )


def test_large_preview_is_bounded_but_reports_full_resolution(
    tmp_path: Path, make_image
) -> None:
    directory = tmp_path / "big-volume"
    make_image(directory / "page.png", size=(2000, 1200), image_format="PNG")
    controller = _controller(tmp_path)
    _import(controller, [str(directory)])
    entry_id = controller.get_state()["queue"][0]["id"]

    result = controller.preview_processing(entry_id, 0, ProcessingSettings().to_dict())

    assert result["ok"] is True
    assert result["original"]["width"] == 2000
    assert result["original"]["height"] == 1200
    assert (
        max(result["original"]["preview_width"], result["original"]["preview_height"])
        == 1600
    )
    assert result["processed"]["width"] == 2000
    assert (
        max(result["processed"]["preview_width"], result["processed"]["preview_height"])
        == 1600
    )
    assert result["processing_enabled"] is False


def test_invalid_preview_requests_are_rejected_with_localized_messages(
    sample_volume: Path, tmp_path: Path
) -> None:
    controller = _controller(tmp_path)
    _import(controller, [str(sample_volume)])
    entry_id = controller.get_state()["queue"][0]["id"]

    result = controller.preview_processing(entry_id, 0, {"brightness": 9})
    assert result["ok"] is False
    assert "Brightness" in result["error"] and "1.5" in result["error"]
    assert controller.preview_processing(entry_id, 99, {})["ok"] is False
    assert controller.preview_processing("missing", 0, {})["ok"] is False

    controller.update_settings({"ui_language": "pl"})
    result_pl = controller.preview_processing(entry_id, 0, {"brightness": 9})
    assert result_pl["ok"] is False
    assert "Jasność" in result_pl["error"] and "1.5" in result_pl["error"]
    assert (
        controller.preview_processing(entry_id, 99, {})["error"]
        == "Ta strona nie jest dostępna."
    )


def test_apply_persists_page_and_processing_state_only_after_apply(
    sample_volume: Path, tmp_path: Path
) -> None:
    controller = _controller(tmp_path)
    _import(controller, [str(sample_volume)])
    entry_id = controller.get_state()["queue"][0]["id"]
    original_thumbnail = controller.get_state()["queue"][0]["thumbnail"]
    settings = ProcessingSettings(
        auto_crop=True, auto_crop_tolerance=7, brightness=1.12, grayscale=True
    )
    payload = _editor_payload(
        page_order=[2, 0, 3, 1],
        excluded=[1],
        cover=2,
        processing=settings.to_dict(),
    )

    result = controller.apply_volume_editor(entry_id, payload)

    assert result["ok"] is True
    row = result["state"]["queue"][0]
    assert row["has_page_edits"] is True
    assert row["has_custom_processing"] is True
    assert row["included_pages"] == 3
    assert row["excluded_pages"] == 1
    assert (
        row["effective_cover_page"] == 3
    )  # displayed page number for original index 2
    assert row["number"] == 1 and row["status"] == "pending"
    assert row["thumbnail"] != original_thumbnail
    saved = controller.get_volume_editor(entry_id)["editor"]
    assert saved["page_order"] == [2, 0, 3, 1]
    assert saved["excluded"] == [1]
    assert saved["cover"] == 2
    assert saved["effective_cover"] == 2
    assert saved["processing"] == settings.to_dict()
    assert any(
        "Volume editor changes saved" in n["message"] for n in _notices(controller)
    )


def test_invalid_editor_payloads_do_not_replace_the_saved_edit(
    sample_volume: Path, tmp_path: Path
) -> None:
    controller = _controller(tmp_path)
    _import(controller, [str(sample_volume)])
    entry_id = controller.get_state()["queue"][0]["id"]
    original = _editor_payload(page_order=[1, 0, 2, 3], cover=1)
    assert controller.apply_volume_editor(entry_id, original)["ok"] is True
    saved_before = controller.get_volume_editor(entry_id)["editor"]

    invalid_payloads = [
        None,
        "text",
        _editor_payload(page_order=[0, 1, 2]),
        _editor_payload(page_order=[0, 1, 1, 2]),
        _editor_payload(page_order=[0, 1, 2, 9]),
        _editor_payload(page_order=[0, 1, 2, True]),
        _editor_payload(excluded="no"),
        _editor_payload(excluded=[0, 0]),
        _editor_payload(excluded=[99]),
        _editor_payload(excluded=[0, 1, 2, 3]),
        _editor_payload(cover=2, excluded=[2]),
        _editor_payload(processing={"brightness": 99}),
        _editor_payload(processing={"auto_crop": "yes"}),
        _editor_payload(processing=[]),
    ]
    for payload in invalid_payloads:
        result = controller.apply_volume_editor(entry_id, payload)
        assert result["ok"] is False and result["error"], payload
        current = controller.get_volume_editor(entry_id)["editor"]
        assert current["page_order"] == saved_before["page_order"]
        assert current["excluded"] == saved_before["excluded"]
        assert current["cover"] == saved_before["cover"]
        assert current["processing"] == saved_before["processing"]

    assert controller.apply_volume_editor("missing", original)["ok"] is False


def test_excluding_the_current_cover_page_requires_clearing_the_cover(
    sample_volume: Path, tmp_path: Path
) -> None:
    controller = _controller(tmp_path)
    _import(controller, [str(sample_volume)])
    entry_id = controller.get_state()["queue"][0]["id"]

    rejected = controller.apply_volume_editor(
        entry_id, _editor_payload(cover=0, excluded=[0])
    )
    assert rejected["ok"] is False
    assert "cover" in rejected["error"].lower()

    accepted = controller.apply_volume_editor(
        entry_id, _editor_payload(cover=None, excluded=[0])
    )
    assert accepted["ok"] is True
    row = accepted["state"]["queue"][0]
    assert row["included_pages"] == 3
    assert row["effective_cover_page"] == 2  # first included page is original index 1
    assert controller.get_volume_editor(entry_id)["editor"]["effective_cover"] == 1


def test_copy_processing_settings_only_never_changes_pages_numbers_or_metadata(
    tmp_path: Path, make_volume
) -> None:
    root = tmp_path / "Series"
    make_volume("Tom 1", root=root, pages=3)
    make_volume("Tom 2", root=root, pages=3)
    make_volume("Tom 3", root=root, pages=3)
    controller = _controller(tmp_path)
    _import(controller, [str(root)], mode="series")
    state = _ready(controller, tmp_path / "out", start_volume=4, verify=True)
    ids = [entry["id"] for entry in state["queue"]]

    source_settings = ProcessingSettings(
        auto_crop=True,
        auto_crop_tolerance=19,
        brightness=1.15,
        sharpness=1.3,
        gamma=1.4,
    )
    source_payload = _editor_payload(
        page_order=[2, 0, 1],
        excluded=[1],
        cover=2,
        processing=source_settings.to_dict(),
    )
    target_two_payload = _editor_payload(
        page_order=[1, 0, 2],
        excluded=[2],
        cover=1,
        processing=ProcessingSettings(grayscale=True).to_dict(),
    )
    target_three_payload = _editor_payload(
        page_order=[1, 2, 0],
        excluded=[],
        cover=1,
        processing=ProcessingSettings(contrast=1.2).to_dict(),
    )
    assert controller.apply_volume_editor(ids[0], source_payload)["ok"] is True
    assert controller.apply_volume_editor(ids[1], target_two_payload)["ok"] is True
    assert controller.apply_volume_editor(ids[2], target_three_payload)["ok"] is True
    controller.set_volume_number(ids[1], 42)

    before = controller.get_state()
    source_edit_before = controller.get_volume_editor(ids[0])["editor"]
    target_two_before = controller.get_volume_editor(ids[1])["editor"]
    target_three_before = controller.get_volume_editor(ids[2])["editor"]

    result = controller.copy_processing_settings(ids[0], [ids[1]])

    row_two = result["queue"][1]
    assert row_two["has_custom_processing"] is True
    assert row_two["has_page_edits"] is True
    assert row_two["number"] == 42
    assert row_two["title"] == before["queue"][1]["title"]
    assert row_two["title"] == "Berserk - Tom 42"
    assert result["settings"]["series"] == before["settings"]["series"]
    assert result["settings"]["author"] == before["settings"]["author"]
    assert result["settings"]["language"] == before["settings"]["language"]
    assert (
        result["settings"]["verify"] is True and result["settings"]["start_volume"] == 4
    )

    after_two = controller.get_volume_editor(ids[1])["editor"]
    assert after_two["processing"] == source_settings.to_dict()
    assert after_two["page_order"] == target_two_before["page_order"] == [1, 0, 2]
    assert after_two["excluded"] == target_two_before["excluded"] == [2]
    assert after_two["cover"] == target_two_before["cover"] == 1
    assert controller.get_volume_editor(ids[2])["editor"] == target_three_before
    assert controller.get_volume_editor(ids[0])["editor"] == source_edit_before
    assert any(
        "Copied processing settings to volumes: 1." in n["message"]
        for n in _notices(controller)
    )

    # All other volumes: the source is omitted and each target's page edits survive.
    result = controller.copy_processing_settings(ids[0])
    for index in (1, 2):
        edit = controller.get_volume_editor(ids[index])["editor"]
        assert edit["processing"] == source_settings.to_dict()
        previous = target_two_before if index == 1 else target_three_before
        assert edit["page_order"] == previous["page_order"]
        assert edit["excluded"] == previous["excluded"]
        assert edit["cover"] == previous["cover"]
    assert result["queue"][1]["number"] == 42
    assert any(
        "Copied processing settings to volumes: 2." in n["message"]
        for n in _notices(controller)
    )


def test_copy_validation_and_no_targets_are_reported_without_mutation(
    tmp_path: Path, make_volume
) -> None:
    root = tmp_path / "Series"
    make_volume("Tom 1", root=root, pages=2)
    controller = _controller(tmp_path)
    _import(controller, [str(root)], mode="series")
    source_id = controller.get_state()["queue"][0]["id"]
    before = controller.get_state()

    response = controller.copy_processing_settings(source_id)
    assert response["queue"] == before["queue"]
    assert any("no other volumes" in n["message"].lower() for n in _notices(controller))

    for targets in (["missing"], [source_id], "all", 5):
        response = controller.copy_processing_settings(source_id, targets)
        assert response["queue"] == before["queue"]
    missing_source = controller.copy_processing_settings("missing")
    assert missing_source["queue"] == before["queue"]
    assert any("source volume" in n["message"].lower() for n in _notices(controller))


def test_invalid_ui_language_is_rejected_in_the_current_interface_language(
    sample_volume: Path, tmp_path: Path
) -> None:
    controller = _controller(tmp_path)
    _import(controller, [str(sample_volume)])
    controller.update_settings({"ui_language": "pl"})

    state = controller.update_settings({"ui_language": "de"})

    assert state["settings"]["ui_language"] == "pl"
    assert any("Język interfejsu" in n["message"] for n in _notices(controller))


def test_ui_language_persists_independently_and_localizes_errors_and_notifications(
    sample_volume: Path, tmp_path: Path
) -> None:
    controller = _controller(tmp_path)
    _ready(
        controller,
        tmp_path / "out",
        language="ja",
        ui_language="pl",
        title_template="{series} #{volume}",
    )
    state = _import(controller, [str(sample_volume)])

    assert state["settings"]["ui_language"] == "pl"
    assert state["settings"]["language"] == "ja"
    assert state["translations"]["editor.title"] == "Edytor woluminu"
    assert state["translations"]["status.pending"] == "Gotowy"
    assert "Wybierz folder docelowy" not in " ".join(state["validation"]["blocking"])
    assert state["queue"][0]["title"] == "Berserk #1"

    stored = json.loads((tmp_path / "settings.json").read_text(encoding="utf-8"))
    assert stored["ui_language"] == "pl"
    assert stored["language"] == "ja"
    reloaded = _controller(tmp_path).get_state()
    assert reloaded["settings"]["ui_language"] == "pl"
    assert reloaded["settings"]["language"] == "ja"
    assert reloaded["translations"]["editor.title"] == "Edytor woluminu"

    # Localized validation messages: series field label and XML detail.
    state = controller.update_settings({"series": "\x01"})
    assert "Seria" in state["validation"]["series_error"]
    assert "XML 1.0" in state["validation"]["series_error"]

    state = controller.update_settings(
        {"series": "Berserk", "title_template": "{publisher}"}
    )
    assert state["validation"]["title_template_error"] is not None
    assert "Nieobsługiwane pole tytułu" in state["validation"]["title_template_error"]
    assert "{series}" in state["validation"]["title_template_error"]
    assert "Napraw" not in (state["validation"]["title_preview_error"] or "")
    assert state["validation"]["title_preview_error"] is not None

    # Localized notices from the editor and copy paths.
    entry_id = state["queue"][0]["id"]
    applied = controller.apply_volume_editor(
        entry_id, _editor_payload(processing={"brightness": 1.1})
    )
    assert applied["ok"] is True
    assert any("Zapisano zmiany" in n["message"] for n in _notices(controller))
    copied = controller.copy_processing_settings(entry_id)
    assert copied["queue"][0]["has_custom_processing"] is True
    assert any("Nie ma innych woluminów" in n["message"] for n in _notices(controller))


@pytest.mark.parametrize("output_format", ["kepub", "cbz"])
def test_controller_conversion_uses_saved_page_edits_without_recompression(
    sample_volume: Path, tmp_path: Path, output_format: str
) -> None:
    controller = _controller(tmp_path)
    _import(controller, [str(sample_volume)])
    entry_id = controller.get_state()["queue"][0]["id"]
    output = tmp_path / f"out-{output_format}"
    _ready(controller, output, output_format=output_format)
    scanned = scan_volume(sample_volume)
    before = _hash_files(sample_volume)
    order = [3, 0, 2]
    payload = _editor_payload(page_order=[3, 1, 0, 2], excluded=[1], cover=0)
    assert controller.apply_volume_editor(entry_id, payload)["ok"] is True
    state = controller.get_state()
    assert state["validation"]["can_convert"] is True

    state = controller.start_conversion()
    assert state["converting"] is True
    assert controller.wait_for_idle(30)

    state = controller.get_state()
    assert state["report"]["outcome"] == "completed"
    assert state["report"]["converted"] == 1
    assert state["queue"][0]["status"] == "completed"
    assert _hash_files(sample_volume) == before
    result_path = output / (
        "Berserk - Tom 01.kepub.epub"
        if output_format == "kepub"
        else "Berserk - Tom 01.cbz"
    )
    with ZipFile(result_path) as archive:
        if output_format == "kepub":
            names = [
                name for name in archive.namelist() if name.startswith("OEBPS/images/")
            ]
            assert names == [
                "OEBPS/images/image_0001.jpg",
                "OEBPS/images/image_0002.jpg",
                "OEBPS/images/image_0003.jpg",
            ]
            document = ElementTree.fromstring(archive.read("OEBPS/content.opf"))
            namespace = {"o": "http://www.idpf.org/2007/opf"}
            cover = [
                item.get("id")
                for item in document.findall("o:manifest/o:item", namespace)
                if "cover-image" in (item.get("properties") or "").split()
            ]
            assert cover == ["image-0002"]
            spine = [
                item.get("idref")
                for item in document.findall("o:spine/o:itemref", namespace)
            ]
            assert spine == ["page-0001", "page-0002", "page-0003"]
        else:
            names = archive.namelist()
            assert names == ["0001.jpg", "0002.jpg", "0003.jpg"]
        assert [archive.read(name) for name in names] == [
            scanned.images[index].source.read_bytes() for index in order
        ]


def test_controller_conversion_applies_processing_to_the_selected_pages(
    sample_volume: Path, tmp_path: Path
) -> None:
    controller = _controller(tmp_path)
    _import(controller, [str(sample_volume)])
    entry_id = controller.get_state()["queue"][0]["id"]
    output = tmp_path / "out"
    _ready(controller, output)
    scanned = scan_volume(sample_volume)
    before = _hash_files(sample_volume)
    settings = ProcessingSettings(
        auto_crop=True,
        auto_crop_tolerance=6,
        auto_crop_safety=1,
        crop_left=2.0,
        brightness=1.1,
        grayscale=True,
        output_margin=1.0,
    )
    order = [3, 1, 0]
    payload = _editor_payload(
        page_order=[3, 1, 2, 0],
        excluded=[2],
        cover=1,
        processing=settings.to_dict(),
    )
    assert controller.apply_volume_editor(entry_id, payload)["ok"] is True

    state = controller.start_conversion()
    assert state["converting"] is True
    assert controller.wait_for_idle(30)

    state = controller.get_state()
    assert state["report"]["converted"] == 1
    assert state["queue"][0]["status"] == "completed"
    assert _hash_files(sample_volume) == before
    with ZipFile(output / "Berserk - Tom 01.kepub.epub") as archive:
        names = [
            name for name in archive.namelist() if name.startswith("OEBPS/images/")
        ]
        assert names == [
            f"OEBPS/images/image_{number:04d}.png" for number in range(1, 4)
        ]
        expected = []
        for index in order:
            with Image.open(scanned.images[index].source) as source:
                processed = apply_processing(source, settings)
            try:
                expected.append(_png_bytes(processed))
            finally:
                processed.close()
        assert [archive.read(name) for name in names] == expected
        document = ElementTree.fromstring(archive.read("OEBPS/content.opf"))
        namespace = {"o": "http://www.idpf.org/2007/opf"}
        cover = [
            item.get("id")
            for item in document.findall("o:manifest/o:item", namespace)
            if "cover-image" in (item.get("properties") or "").split()
        ]
        assert cover == ["image-0002"]


def test_removed_volume_editor_state_is_released(
    sample_volume: Path, tmp_path: Path
) -> None:
    controller = _controller(tmp_path)
    _import(controller, [str(sample_volume)])
    entry_id = controller.get_state()["queue"][0]["id"]
    assert (
        controller.apply_volume_editor(entry_id, _editor_payload(cover=2))["ok"] is True
    )

    controller.remove_volume(entry_id)

    assert controller.get_volume_editor(entry_id)["ok"] is False
    assert controller.get_editor_thumbnail(entry_id, 2)["ok"] is False
    assert entry_id not in controller._edits
