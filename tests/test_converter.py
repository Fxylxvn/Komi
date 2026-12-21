"""End-to-end tests for conversion, batch behavior, output safety, and progress."""

from __future__ import annotations

import zipfile
from hashlib import sha256
from pathlib import Path
from threading import Event
from xml.etree import ElementTree

import pytest

from core.archive import ArchiveValidationError, VerificationError, verify_images
from core.cbz import image_entry_names, validate_cbz
from core.converter import (
    ConversionCancelled,
    ConversionOptions,
    OutputCollisionError,
    ProgressStage,
    ResultStatus,
    convert,
)
from core.errors import KomiError
from core.kepub import PACKAGE_PATH, image_entry_paths
from core.metadata import InvalidMetadataError, InvalidTitleTemplateError
from core.scanner import NoVolumesError, scan_volume

OPF = "http://www.idpf.org/2007/opf"
DC = "http://purl.org/dc/elements/1.1/"


def _options(source: Path, output: Path, **overrides) -> ConversionOptions:
    values: dict[str, object] = {
        "source": source,
        "output": output,
        "series": "Berserk",
        "author": "Kentaro Miura",
    }
    values.update(overrides)
    return ConversionOptions(**values)


def _snapshot(directory: Path) -> dict[str, str]:
    return {
        path.relative_to(directory).as_posix(): sha256(path.read_bytes()).hexdigest()
        for path in sorted(directory.rglob("*"))
        if path.is_file()
    }


def _temporary_files(directory: Path) -> list[Path]:
    if not directory.exists():
        return []
    return [path for path in directory.rglob("*") if path.name.endswith(".tmp")]


def _opf(path: Path) -> ElementTree.Element:
    with zipfile.ZipFile(path) as archive:
        return ElementTree.fromstring(archive.read(PACKAGE_PATH))


def test_single_kepub_conversion_reports_sizes_and_leaves_source_untouched(
    sample_volume: Path, tmp_path: Path
) -> None:
    output = tmp_path / "out"
    before = _snapshot(sample_volume)
    scanned = scan_volume(sample_volume)

    report = convert(_options(sample_volume, output, verify=True))

    assert len(report.results) == 1
    result = report.results[0]
    assert result.status is ResultStatus.CONVERTED
    assert result.volume_number == 1
    assert result.title == "Berserk - Tom 01"
    assert result.pages == 4
    assert result.verified is True
    assert result.output_path == output / "Berserk - Tom 01.kepub.epub"
    assert result.output_path.is_file()
    assert result.message == ""
    assert result.input_bytes == sum(image.byte_size for image in scanned.images)
    assert result.output_bytes == result.output_path.stat().st_size
    assert result.size_difference_bytes == result.output_bytes - result.input_bytes
    assert report.successful_results == (result,)
    assert report.failed_results == ()
    assert report.skipped_results == ()
    assert report.output_directory == output.resolve()
    assert report.total_input_bytes == result.input_bytes
    assert report.total_output_bytes == result.output_bytes
    assert report.total_size_difference_bytes == result.size_difference_bytes
    assert report.elapsed_seconds >= 0
    assert _snapshot(sample_volume) == before
    assert _temporary_files(output) == []


def test_single_cbz_conversion_uses_unicode_metadata_and_reserved_name_safely(
    sample_volume: Path, tmp_path: Path
) -> None:
    output = tmp_path / "out"
    report = convert(
        _options(
            sample_volume,
            output,
            series="CON",
            author="三浦 建太郎",
            language="ja",
            title_template="{series}",
            output_format="cbz",
            verify=True,
        )
    )

    result = report.results[0]
    assert result.status is ResultStatus.CONVERTED
    assert result.title == "CON"
    assert result.verified is True
    assert result.output_path.name == "_CON.cbz"
    assert result.output_path.is_file()
    validate_cbz(result.output_path, scan_volume(sample_volume))
    assert _temporary_files(output) == []


def test_filename_is_sanitized_but_embedded_title_and_ltr_are_preserved(
    sample_volume: Path, tmp_path: Path
) -> None:
    output = tmp_path / "out"
    series = 'A/B: "C"?'
    report = convert(
        _options(
            sample_volume,
            output,
            series=series,
            title_template="{series} #{volume}",
            start_volume=4,
            direction="ltr",
        )
    )

    result = report.results[0]
    assert result.title == f"{series} #4"
    assert result.output_path.name == "A_B_ _C__ #4.kepub.epub"
    assert result.output_path.parent == output.resolve()
    package = _opf(result.output_path)
    assert package.findtext(f"{{{OPF}}}metadata/{{{DC}}}title") == result.title
    spine = package.find(f"{{{OPF}}}spine")
    assert spine is not None
    assert spine.get("page-progression-direction") == "ltr"
    position = package.find(
        f"{{{OPF}}}metadata/{{{OPF}}}meta[@property='group-position']"
    )
    assert position is not None and position.text == "4"


def test_batch_uses_natural_directory_order_and_configured_start_number(
    make_volume, tmp_path: Path
) -> None:
    collection = tmp_path / "collection"
    make_volume("Tom 10", root=collection)
    make_volume("Tom 2", root=collection)
    make_volume("Tom 1", root=collection)
    output = tmp_path / "out"

    report = convert(
        _options(
            collection,
            output,
            batch=True,
            start_volume=5,
            output_format="cbz",
        )
    )

    assert [result.source_directory.name for result in report.results] == [
        "Tom 1",
        "Tom 2",
        "Tom 10",
    ]
    assert [result.volume_number for result in report.results] == [5, 6, 7]
    assert [result.title for result in report.results] == [
        "Berserk - Tom 05",
        "Berserk - Tom 06",
        "Berserk - Tom 07",
    ]
    assert all(result.status is ResultStatus.CONVERTED for result in report.results)
    assert sorted(path.name for path in output.iterdir()) == [
        "Berserk - Tom 05.cbz",
        "Berserk - Tom 06.cbz",
        "Berserk - Tom 07.cbz",
    ]
    assert _temporary_files(output) == []


def test_failed_empty_and_corrupt_volumes_keep_later_numbers_and_do_not_stop_batch(
    make_volume, tmp_path: Path
) -> None:
    collection = tmp_path / "collection"
    make_volume("Volume 1", root=collection)
    broken = collection / "Volume 2"
    broken.mkdir()
    (broken / "001.jpg").write_bytes(b"not an image")
    (collection / "Volume 3").mkdir()
    make_volume("Volume 4", root=collection)
    output = tmp_path / "out"

    report = convert(
        _options(collection, output, batch=True, start_volume=5, output_format="cbz")
    )

    assert [result.volume_number for result in report.results] == [5, 6, 7, 8]
    assert [result.title for result in report.results] == [
        "Berserk - Tom 05",
        "Berserk - Tom 06",
        "Berserk - Tom 07",
        "Berserk - Tom 08",
    ]
    assert [result.status for result in report.results] == [
        ResultStatus.CONVERTED,
        ResultStatus.FAILED,
        ResultStatus.FAILED,
        ResultStatus.CONVERTED,
    ]
    assert report.successful_results[0].output_path.name == "Berserk - Tom 05.cbz"
    assert report.successful_results[1].output_path.name == "Berserk - Tom 08.cbz"
    assert len(report.failed_results) == 2
    assert not (output / "Berserk - Tom 06.cbz").exists()
    assert not (output / "Berserk - Tom 07.cbz").exists()
    assert "001.jpg" in report.failed_results[0].message
    assert "contains no supported images" in report.failed_results[1].message
    assert report.successful_results[0].pages == 3
    assert report.successful_results[1].pages == 3
    assert report.total_input_bytes == sum(
        result.input_bytes for result in report.successful_results
    )
    assert _temporary_files(output) == []


def test_existing_output_is_skipped_without_overwrite_and_replaced_with_it(
    sample_volume: Path, tmp_path: Path, make_image
) -> None:
    output = tmp_path / "out"
    options = _options(sample_volume, output, verify=True)
    first = convert(options)
    destination = first.results[0].output_path
    archive_before = destination.read_bytes()

    updated_image = scan_volume(sample_volume).images[0].source
    make_image(updated_image, size=(145, 205), quality=83)
    assert updated_image.read_bytes() != b""

    second = convert(options)
    skipped = second.results[0]
    assert skipped.status is ResultStatus.SKIPPED
    assert skipped.pages == 0
    assert skipped.output_bytes == 0
    assert "already exists" in skipped.message
    assert destination.read_bytes() == archive_before
    assert second.successful_results == ()
    assert second.total_input_bytes == 0
    assert _temporary_files(output) == []

    third = convert(_options(sample_volume, output, verify=True, overwrite=True))
    replaced = third.results[0]
    assert replaced.status is ResultStatus.CONVERTED
    assert replaced.verified is True
    assert replaced.output_path == destination
    assert destination.read_bytes() != archive_before
    with zipfile.ZipFile(destination) as archive:
        assert archive.read("OEBPS/images/image_0001.jpg") == updated_image.read_bytes()
    assert _temporary_files(output) == []


def test_colliding_generated_filenames_are_rejected_before_conversion(
    make_volume, tmp_path: Path
) -> None:
    collection = tmp_path / "collection"
    make_volume("Tom 1", root=collection)
    make_volume("Tom 2", root=collection)
    output = tmp_path / "out"

    with pytest.raises(OutputCollisionError, match="filename collision") as caught:
        convert(
            _options(
                collection,
                output,
                batch=True,
                title_template="{series}",
            )
        )

    assert "{volume}" in str(caught.value)
    assert not output.exists()


def test_output_directory_is_not_treated_as_a_batch_volume(
    make_volume, make_image, tmp_path: Path
) -> None:
    collection = tmp_path / "collection"
    make_volume("Tom 1", root=collection)
    make_volume("Tom 2", root=collection)
    output = collection / "Output"
    precious = make_image(output / "precious.jpg", size=(33, 44))
    precious_bytes = precious.read_bytes()

    report = convert(
        _options(
            collection,
            output,
            batch=True,
            start_volume=1,
            output_format="cbz",
        )
    )

    assert len(report.results) == 2
    assert [result.volume_number for result in report.results] == [1, 2]
    assert all(result.status is ResultStatus.CONVERTED for result in report.results)
    assert precious.read_bytes() == precious_bytes
    assert sorted(path.name for path in output.iterdir()) == [
        "Berserk - Tom 01.cbz",
        "Berserk - Tom 02.cbz",
        "precious.jpg",
    ]


def test_progress_events_cover_volume_pages_conversion_verification_and_completion(
    sample_volume: Path, tmp_path: Path
) -> None:
    events = []
    report = convert(
        _options(sample_volume, tmp_path / "out", verify=True),
        progress=events.append,
    )

    assert report.results[0].status is ResultStatus.CONVERTED
    assert events
    assert {(event.volume_index, event.volume_total) for event in events} == {(1, 1)}
    assert events[0].stage is ProgressStage.STARTING
    assert events[-1].stage is ProgressStage.COMPLETED
    assert events[-1].current_page == events[-1].total_pages == 4
    assert events[-1].progress == 1.0
    assert events[0].progress == 0.0

    converting = [event for event in events if event.stage is ProgressStage.CONVERTING]
    verifying = [event for event in events if event.stage is ProgressStage.VERIFYING]
    assert [event.current_page for event in converting] == [0, 1, 2, 3, 4]
    assert [event.current_page for event in verifying] == [0, 1, 2, 3, 4]
    assert all(event.total_pages == 4 for event in converting + verifying)
    assert all(event.title == "Berserk - Tom 01" for event in events)


def test_cancellation_removes_the_temporary_archive_and_keeps_an_existing_output(
    sample_volume: Path, tmp_path: Path
) -> None:
    output = tmp_path / "out"
    output.mkdir()
    destination = output / "Berserk - Tom 01.kepub.epub"
    destination.write_bytes(b"existing completed archive")

    def interrupt(event) -> None:
        if event.stage is ProgressStage.CONVERTING and event.current_page == 1:
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        convert(
            _options(sample_volume, output, overwrite=True),
            progress=interrupt,
        )

    assert destination.read_bytes() == b"existing completed archive"
    assert _temporary_files(output) == []


def test_cooperative_cancellation_stops_between_pages_and_cleans_the_temporary_archive(
    sample_volume: Path, tmp_path: Path
) -> None:
    output = tmp_path / "out"
    output.mkdir()
    destination = output / "Berserk - Tom 01.kepub.epub"
    destination.write_bytes(b"existing completed archive")
    cancel = Event()
    events = []

    def request_cancel(event) -> None:
        events.append(event)
        if event.stage is ProgressStage.CONVERTING and event.current_page == 1:
            cancel.set()

    with pytest.raises(ConversionCancelled, match="cancelled"):
        convert(
            _options(sample_volume, output, overwrite=True),
            progress=request_cancel,
            cancel=cancel,
        )

    assert destination.read_bytes() == b"existing completed archive"
    assert _temporary_files(output) == []
    assert events[-1].stage is ProgressStage.CANCELLED
    assert events[-1].current_page == 1
    assert events[-1].total_pages == 4


def test_batch_cooperative_cancellation_keeps_completed_volumes_and_stops_later_ones(
    make_volume, tmp_path: Path
) -> None:
    collection = tmp_path / "collection"
    make_volume("Volume 1", root=collection)
    make_volume("Volume 2", root=collection)
    output = tmp_path / "out"
    cancel = Event()

    def request_cancel(event) -> None:
        if event.stage is ProgressStage.COMPLETED:
            cancel.set()

    with pytest.raises(ConversionCancelled):
        convert(
            _options(collection, output, batch=True, output_format="cbz"),
            progress=request_cancel,
            cancel=cancel,
        )

    assert (output / "Berserk - Tom 01.cbz").is_file()
    assert not (output / "Berserk - Tom 02.cbz").exists()
    assert _temporary_files(output) == []


def test_build_failure_removes_temp_and_preserves_existing_output(
    sample_volume: Path, tmp_path: Path, monkeypatch
) -> None:
    output = tmp_path / "out"
    output.mkdir()
    destination = output / "Berserk - Tom 01.kepub.epub"
    destination.write_bytes(b"previous validated archive")

    def fail_after_partial_write(temporary, *_args, **_kwargs) -> None:
        Path(temporary).write_bytes(b"incomplete archive data")
        raise RuntimeError("simulated build failure")

    monkeypatch.setattr("core.converter.build_kepub", fail_after_partial_write)
    report = convert(_options(sample_volume, output, overwrite=True))

    result = report.results[0]
    assert result.status is ResultStatus.FAILED
    assert "simulated build failure" in result.message
    assert result.verified is False
    assert destination.read_bytes() == b"previous validated archive"
    assert _temporary_files(output) == []
    assert len(report.failed_results) == 1
    assert _snapshot(output) == {
        "Berserk - Tom 01.kepub.epub": sha256(b"previous validated archive").hexdigest()
    }


def test_validation_failure_never_publishes_the_temporary_file(
    sample_volume: Path, tmp_path: Path, monkeypatch
) -> None:
    output = tmp_path / "out"
    output.mkdir()

    def reject(*_args, **_kwargs) -> None:
        raise ArchiveValidationError("simulated validation failure")

    monkeypatch.setattr("core.converter.validate_kepub", reject)
    report = convert(_options(sample_volume, output))

    result = report.results[0]
    assert result.status is ResultStatus.FAILED
    assert "simulated validation failure" in result.message
    assert list(output.iterdir()) == []
    assert _temporary_files(output) == []


def test_sha256_verification_detects_modified_and_missing_archived_images(
    tmp_path: Path, make_image
) -> None:
    source = make_image(tmp_path / "original.jpg")
    archive_path = tmp_path / "archive.zip"
    with zipfile.ZipFile(archive_path, "w") as archive:
        archive.writestr("page.jpg", b"different bytes")

    with pytest.raises(VerificationError, match="SHA-256 mismatch"):
        verify_images(archive_path, [(source, "page.jpg")])
    with pytest.raises(VerificationError, match="is missing"):
        verify_images(archive_path, [(source, "missing.jpg")])

    seen: list[tuple[int, int]] = []
    with zipfile.ZipFile(archive_path, "w") as archive:
        archive.writestr("page.jpg", source.read_bytes())
    verify_images(
        archive_path,
        [(source, "page.jpg")],
        progress=lambda current, total: seen.append((current, total)),
    )
    assert seen == [(1, 1)]


def test_invalid_configuration_raises_actionable_errors_before_writing(
    sample_volume: Path, tmp_path: Path
) -> None:
    output = tmp_path / "never-created"
    with pytest.raises(KomiError, match="does not exist"):
        convert(_options(tmp_path / "missing", output))

    file_path = tmp_path / "not-a-directory.txt"
    file_path.write_text("content", encoding="utf-8")
    with pytest.raises(KomiError, match="not a directory"):
        convert(_options(file_path, output))
    with pytest.raises(KomiError, match="Output path is not a directory"):
        convert(_options(sample_volume, file_path))
    with pytest.raises(InvalidMetadataError, match="must not be empty"):
        convert(_options(sample_volume, output, author="   "))
    with pytest.raises(InvalidTitleTemplateError, match="Only \\{series\\}"):
        convert(_options(sample_volume, output, title_template="{publisher}"))
    with pytest.raises(KomiError, match="positive integer"):
        convert(_options(sample_volume, output, start_volume=0))

    empty_root = tmp_path / "empty-root"
    empty_root.mkdir()
    with pytest.raises(NoVolumesError, match="No volume subdirectories"):
        convert(_options(empty_root, output, batch=True))
    assert not output.exists()


def test_single_empty_volume_becomes_a_failed_result_not_an_uncaught_exception(
    tmp_path: Path,
) -> None:
    source = tmp_path / "empty volume"
    source.mkdir()
    output = tmp_path / "out"

    report = convert(_options(source, output))

    result = report.results[0]
    assert result.status is ResultStatus.FAILED
    assert "contains no supported images" in result.message
    assert list(output.iterdir()) == []


@pytest.mark.parametrize("output_format", ["kepub", "cbz"])
def test_complete_multi_volume_collection_converts_losslessly_to_both_formats(
    make_volume, tmp_path: Path, output_format: str
) -> None:
    collection = tmp_path / "collection"
    make_volume("Tom 01", root=collection, pages=4)
    make_volume("Tom 02", root=collection, pages=3, start=5)
    make_volume("Tom 10", root=collection, pages=2, start=11)
    series = "Żółć & 三浦"
    author = "Jan Kowalski & 作者"
    output = tmp_path / f"out-{output_format}"

    report = convert(
        _options(
            collection,
            output,
            batch=True,
            series=series,
            author=author,
            language="ja",
            start_volume=1,
            output_format=output_format,
            verify=True,
        )
    )

    assert len(report.results) == 3
    assert [result.volume_number for result in report.results] == [1, 2, 3]
    assert all(result.status is ResultStatus.CONVERTED for result in report.results)
    assert all(result.verified is True for result in report.results)
    assert [result.pages for result in report.results] == [4, 3, 2]
    assert [result.title for result in report.results] == [
        f"{series} - Tom 01",
        f"{series} - Tom 02",
        f"{series} - Tom 03",
    ]
    assert report.total_input_bytes == sum(
        result.input_bytes for result in report.results
    )
    assert report.total_output_bytes == sum(
        result.output_path.stat().st_size for result in report.results
    )
    assert len(list(output.iterdir())) == 3
    assert _temporary_files(output) == []

    for result in report.results:
        volume = scan_volume(result.source_directory)
        if output_format == "cbz":
            validate_cbz(result.output_path, volume)
            archived_names = image_entry_names(volume)
        else:
            package = _opf(result.output_path)
            assert package.findtext(f"{{{OPF}}}metadata/{{{DC}}}title") == result.title
            assert package.findtext(f"{{{OPF}}}metadata/{{{DC}}}creator") == author
            assert package.findtext(f"{{{OPF}}}metadata/{{{DC}}}language") == "ja"
            archived_names = image_entry_paths(volume)
        with zipfile.ZipFile(result.output_path) as archive:
            for image, archive_name in zip(volume.images, archived_names):
                assert (
                    sha256(archive.read(archive_name)).digest()
                    == sha256(image.source.read_bytes()).digest()
                )
