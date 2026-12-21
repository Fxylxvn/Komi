"""Orchestrate lossless single-volume and batch conversions."""

from __future__ import annotations

import stat
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from threading import Event

from PIL import Image

from .archive import (
    create_temporary_archive,
    discard_temporary,
    publish_archive,
    verify_images,
)
from .cbz import build_cbz, image_entry_names, validate_cbz
from .errors import KomiError
from .kepub import build_kepub, image_entry_paths, validate_kepub
from .metadata import (
    DEFAULT_LANGUAGE,
    DEFAULT_TITLE_TEMPLATE,
    create_book_metadata,
    filename_for_title,
    generate_title,
    validate_metadata_values,
    validate_title_template,
)
from .processing import (
    ProcessingSettings,
    apply_processing,
    encode_processed_image,
    images_have_identical_pixels,
)
from .scanner import (
    ImageInfo,
    Volume,
    discover_volume_directories,
    scan_volume,
)


class OutputFormat(str, Enum):
    """Supported output archive formats."""

    KEPUB = "kepub"
    CBZ = "cbz"


class ReadingDirection(str, Enum):
    """Page progression direction; source page order is never reversed."""

    RTL = "rtl"
    LTR = "ltr"


class ProgressStage(str, Enum):
    """Stages reported by the conversion engine."""

    STARTING = "starting"
    CONVERTING = "converting"
    VERIFYING = "verifying"
    COMPLETED = "completed"
    SKIPPED = "skipped"
    FAILED = "failed"
    CANCELLED = "cancelled"


class ResultStatus(str, Enum):
    """Final outcome for one planned volume."""

    CONVERTED = "converted"
    SKIPPED = "skipped"
    FAILED = "failed"


class ConversionError(KomiError):
    """Raised when conversion cannot be planned or started safely."""


class OutputCollisionError(ConversionError):
    """Raised when two planned volumes would publish the same output filename."""


class ConversionCancelled(KomiError):
    """Raised when a caller-requested cancellation stops conversion safely."""


@dataclass(frozen=True)
class ConversionOptions:
    """All inputs for one independent conversion operation."""

    source: Path
    series: str
    author: str
    output: Path
    batch: bool = False
    language: str = DEFAULT_LANGUAGE
    start_volume: int = 1
    title_template: str = DEFAULT_TITLE_TEMPLATE
    direction: ReadingDirection = ReadingDirection.RTL
    output_format: OutputFormat = OutputFormat.KEPUB
    verify: bool = False
    overwrite: bool = False
    page_selection: PageSelection | None = None


@dataclass(frozen=True)
class PageSelection:
    """Optional exporter-facing page edits for one already-scanned volume.

    ``order`` contains included original zero-based page indices in reading
    order. ``None`` means every page in source order. ``cover`` is an original
    page index and defaults to the first included page. Only when processing
    is enabled are pages re-encoded as lossless PNG files for export.
    """

    order: tuple[int, ...] | None = None
    cover: int | None = None
    processing: ProcessingSettings = field(default_factory=ProcessingSettings)


@dataclass(frozen=True)
class ProgressEvent:
    """UI-independent progress information for one volume and page."""

    stage: ProgressStage
    volume_index: int
    volume_total: int
    title: str
    current_page: int
    total_pages: int

    @property
    def progress(self) -> float:
        """Fraction of the current volume's pages completed, from 0 to 1."""
        if self.total_pages == 0:
            return 0.0
        return self.current_page / self.total_pages


@dataclass(frozen=True)
class VolumeResult:
    """Outcome and size information for one planned volume."""

    volume_number: int
    source_directory: Path
    title: str
    output_path: Path
    status: ResultStatus
    pages: int = 0
    input_bytes: int = 0
    output_bytes: int = 0
    elapsed_seconds: float = 0.0
    verified: bool = False
    message: str = ""
    message_code: str | None = None
    message_params: dict[str, object] = field(default_factory=dict)

    @property
    def size_difference_bytes(self) -> int:
        """Archive size minus the total size of its source images."""
        return self.output_bytes - self.input_bytes


@dataclass(frozen=True)
class ConversionReport:
    """Final results and aggregate sizes for a conversion operation."""

    results: tuple[VolumeResult, ...]
    elapsed_seconds: float
    output_directory: Path

    @property
    def successful_results(self) -> tuple[VolumeResult, ...]:
        return tuple(
            result for result in self.results if result.status is ResultStatus.CONVERTED
        )

    @property
    def skipped_results(self) -> tuple[VolumeResult, ...]:
        return tuple(
            result for result in self.results if result.status is ResultStatus.SKIPPED
        )

    @property
    def failed_results(self) -> tuple[VolumeResult, ...]:
        return tuple(
            result for result in self.results if result.status is ResultStatus.FAILED
        )

    @property
    def total_input_bytes(self) -> int:
        """Total source image size for successfully converted volumes."""
        return sum(result.input_bytes for result in self.successful_results)

    @property
    def total_output_bytes(self) -> int:
        """Total archive size for successfully converted volumes."""
        return sum(result.output_bytes for result in self.successful_results)

    @property
    def total_size_difference_bytes(self) -> int:
        return self.total_output_bytes - self.total_input_bytes


@dataclass(frozen=True)
class _VolumePlan:
    index: int
    directory: Path
    number: int
    title: str
    destination: Path


OUTPUT_SUFFIXES = {
    OutputFormat.KEPUB: ".kepub.epub",
    OutputFormat.CBZ: ".cbz",
}


def convert(
    options: ConversionOptions,
    progress: Callable[[ProgressEvent], None] | None = None,
    cancel: Event | None = None,
) -> ConversionReport:
    """Convert the selected volume or immediate subdirectories sequentially.

    Invalid configuration raises an exception before anything is converted.
    Problems confined to one volume become failed results, so later volumes
    keep their planned numbers and can still be converted.

    If ``cancel`` is set, conversion raises ``ConversionCancelled`` at the
    next safe page boundary. Completed outputs are kept and unpublished
    temporary archives are removed.
    """
    started = time.perf_counter()
    _raise_if_cancelled(cancel)
    source = _validated_source(Path(options.source).expanduser())
    output_format = _output_format(options.output_format)
    direction = _direction(options.direction)
    series, author, language = validate_metadata_values(
        options.series, options.author, options.language
    )
    validate_title_template(options.title_template)
    start_volume = _validated_start_volume(options.start_volume)

    output = Path(options.output).expanduser()
    try:
        output_status = output.stat()
    except FileNotFoundError:
        pass
    except OSError as exc:
        raise ConversionError(
            f"Could not access output path '{output}': {exc}",
            code="convert.output_access",
            params={"path": output, "message": str(exc)},
        ) from exc
    else:
        if not stat.S_ISDIR(output_status.st_mode):
            raise ConversionError(
                f"Output path is not a directory: '{output}'.",
                code="convert.output_not_directory",
                params={"path": output},
            )
    output_directory = output.resolve(strict=False)

    directories = (
        discover_volume_directories(source, exclude=output_directory)
        if options.batch
        else [source]
    )
    suffix = OUTPUT_SUFFIXES[output_format]
    plans: list[_VolumePlan] = []
    for index, directory in enumerate(directories):
        number = start_volume + index
        title = generate_title(series, number, options.title_template)
        destination = output_directory / filename_for_title(title, suffix)
        if (
            destination.parent != output_directory
            or Path(destination.name).name != destination.name
        ):
            raise ConversionError(
                f"Generated filename would escape the output directory: '{title}'.",
                code="convert.filename_escape",
                params={"title": title},
            )
        plans.append(
            _VolumePlan(
                index=index + 1,
                directory=directory,
                number=number,
                title=title,
                destination=destination,
            )
        )
    _check_collisions(plans)

    try:
        output_directory.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise ConversionError(
            f"Could not create output directory '{output_directory}': {exc}",
            code="convert.output_create_failed",
            params={"path": output_directory, "message": str(exc)},
        ) from exc

    results: list[VolumeResult] = []
    total = len(plans)
    for plan in plans:
        _raise_if_cancelled(cancel)
        results.append(
            _convert_plan(
                plan=plan,
                total=total,
                options=options,
                output_format=output_format,
                direction=direction,
                series=series,
                author=author,
                language=language,
                progress=progress,
                cancel=cancel,
            )
        )

    return ConversionReport(
        results=tuple(results),
        elapsed_seconds=time.perf_counter() - started,
        output_directory=output_directory,
    )


def _convert_plan(
    *,
    plan: _VolumePlan,
    total: int,
    options: ConversionOptions,
    output_format: OutputFormat,
    direction: ReadingDirection,
    series: str,
    author: str,
    language: str,
    progress: Callable[[ProgressEvent], None] | None,
    cancel: Event | None,
) -> VolumeResult:
    started = time.perf_counter()
    pages = 0
    input_bytes = 0
    last_page = 0

    def elapsed() -> float:
        return time.perf_counter() - started

    def emit(stage: ProgressStage, current_page: int, total_pages: int) -> None:
        nonlocal last_page
        last_page = current_page
        if progress is not None:
            progress(
                ProgressEvent(
                    stage=stage,
                    volume_index=plan.index,
                    volume_total=total,
                    title=plan.title,
                    current_page=current_page,
                    total_pages=total_pages,
                )
            )

    def report_page(stage: ProgressStage) -> Callable[[int, int], None]:
        def report(current: int, count: int) -> None:
            emit(stage, current, count)
            _raise_if_cancelled(cancel)

        return report

    def result(
        status: ResultStatus,
        *,
        output_bytes: int = 0,
        verified: bool = False,
        message: str = "",
        message_code: str | None = None,
        message_params: dict[str, object] | None = None,
    ) -> VolumeResult:
        return VolumeResult(
            volume_number=plan.number,
            source_directory=plan.directory,
            title=plan.title,
            output_path=plan.destination,
            status=status,
            pages=pages,
            input_bytes=input_bytes,
            output_bytes=output_bytes,
            elapsed_seconds=elapsed(),
            verified=verified,
            message=message,
            message_code=message_code,
            message_params=dict(message_params or {}),
        )

    temporary: Path | None = None
    prepared: _PreparedExportVolume | None = None
    try:
        _raise_if_cancelled(cancel)
        if plan.destination.exists() or plan.destination.is_symlink():
            if not plan.destination.is_file():
                emit(ProgressStage.FAILED, 0, 0)
                return result(
                    ResultStatus.FAILED,
                    message=(
                        f"Output path exists but is not a regular file: "
                        f"'{plan.destination}'."
                    ),
                    message_code="convert.output_not_regular_file",
                    message_params={"path": str(plan.destination)},
                )
            if not options.overwrite:
                emit(ProgressStage.SKIPPED, 0, 0)
                return result(
                    ResultStatus.SKIPPED,
                    message=(
                        f"Output file already exists: '{plan.destination}'. "
                        "Use --overwrite to replace it."
                    ),
                    message_code="convert.output_skipped",
                    message_params={"path": str(plan.destination)},
                )

        emit(ProgressStage.STARTING, 0, 0)
        _raise_if_cancelled(cancel)
        original_volume = scan_volume(plan.directory)
        prepared = _prepare_export_volume(
            original_volume, options.page_selection, cancel
        )
        volume = prepared.volume
        pages = prepared.pages
        input_bytes = prepared.input_bytes
        emit(ProgressStage.CONVERTING, 0, pages)
        _raise_if_cancelled(cancel)
        metadata = create_book_metadata(
            series=series,
            author=author,
            language=language,
            volume=plan.number,
            title_template=options.title_template,
        )

        _raise_if_cancelled(cancel)
        temporary = create_temporary_archive(plan.destination)

        if output_format is OutputFormat.KEPUB:
            build_kepub(
                temporary,
                volume,
                metadata,
                direction.value,
                report_page(ProgressStage.CONVERTING),
                cover_index=prepared.cover_index,
            )
            _raise_if_cancelled(cancel)
            validate_kepub(
                temporary,
                volume,
                metadata,
                direction.value,
                cover_index=prepared.cover_index,
            )
        else:
            build_cbz(
                temporary,
                volume,
                report_page(ProgressStage.CONVERTING),
            )
            _raise_if_cancelled(cancel)
            validate_cbz(temporary, volume)

        _raise_if_cancelled(cancel)
        if options.verify:
            emit(ProgressStage.VERIFYING, 0, pages)
            images_to_verify = _verification_pairs(volume, output_format)
            verify_images(
                temporary,
                images_to_verify,
                report_page(ProgressStage.VERIFYING),
            )
            _raise_if_cancelled(cancel)

        _raise_if_cancelled(cancel)
        publish_archive(temporary, plan.destination, options.overwrite)
        temporary = None

        output_bytes = plan.destination.stat().st_size
        emit(ProgressStage.COMPLETED, pages, pages)
        return result(
            ResultStatus.CONVERTED,
            output_bytes=output_bytes,
            verified=options.verify,
        )
    except ConversionCancelled:
        emit(ProgressStage.CANCELLED, last_page, pages)
        raise
    except FileExistsError:
        message = (
            f"Output file already exists: '{plan.destination}'. "
            "Use --overwrite to replace it."
        )
        emit(ProgressStage.FAILED, last_page, pages)
        return result(
            ResultStatus.FAILED,
            message=message,
            message_code="convert.output_exists",
            message_params={"path": str(plan.destination)},
        )
    except Exception as exc:
        if isinstance(exc, KomiError):
            message = str(exc)
            message_code = exc.code
            message_params = exc.params
        elif isinstance(exc, OSError):
            message = f"File operation failed: {exc}"
            message_code = "common.file_operation_failed"
            message_params = {"message": str(exc)}
        else:
            message = f"Unexpected {type(exc).__name__}: {exc}"
            message_code = "common.unexpected_error"
            message_params = {"type": type(exc).__name__, "message": str(exc)}
        emit(ProgressStage.FAILED, last_page, pages)
        return result(
            ResultStatus.FAILED,
            message=message,
            message_code=message_code,
            message_params=message_params,
        )
    finally:
        if temporary is not None:
            discard_temporary(temporary)
        if prepared is not None:
            prepared.cleanup()


@dataclass
class _PreparedExportVolume:
    volume: Volume
    cover_index: int
    pages: int
    input_bytes: int
    temporary_directory: tempfile.TemporaryDirectory | None = None

    def cleanup(self) -> None:
        if self.temporary_directory is not None:
            self.temporary_directory.cleanup()


def _prepare_export_volume(
    original: Volume,
    selection: PageSelection | None,
    cancel: Event | None,
) -> _PreparedExportVolume:
    """Apply page order, exclusions, cover, and optional processing decisions."""
    original_count = len(original.images)
    if selection is None:
        return _PreparedExportVolume(
            volume=original,
            cover_index=0,
            pages=original_count,
            input_bytes=sum(image.byte_size for image in original.images),
        )
    if not isinstance(selection, PageSelection):
        raise ConversionError(
            "The page selection is not valid.",
            code="convert.invalid_page_selection",
            params={"reason": "not a PageSelection"},
        )

    raw_order: object = (
        tuple(range(original_count)) if selection.order is None else selection.order
    )
    if not isinstance(raw_order, (tuple, list)):
        raise ConversionError(
            "The page order is not valid.",
            code="convert.invalid_page_selection",
            params={"reason": "order is not a list"},
        )
    order = tuple(raw_order)
    if (
        not order
        or len(set(order)) != len(order)
        or any(
            isinstance(index, bool)
            or not isinstance(index, int)
            or not 0 <= index < original_count
            for index in order
        )
    ):
        raise ConversionError(
            "The page order is not valid.",
            code="convert.invalid_page_selection",
            params={"reason": "invalid page indexes"},
        )
    cover = selection.cover
    if cover is not None and (
        isinstance(cover, bool) or not isinstance(cover, int) or cover not in order
    ):
        raise ConversionError(
            "The selected cover must be an included page.",
            code="convert.invalid_page_selection",
            params={"reason": "cover is not an included page"},
        )
    processing = selection.processing
    if not isinstance(processing, ProcessingSettings):
        raise ConversionError(
            "The processing settings are not valid.",
            code="convert.invalid_page_selection",
            params={"reason": "processing is not ProcessingSettings"},
        )

    cover_index = order.index(cover) if cover is not None else 0
    input_bytes = sum(original.images[index].byte_size for index in order)
    if not processing.enabled:
        return _PreparedExportVolume(
            volume=Volume(
                directory=original.directory,
                images=tuple(original.images[index] for index in order),
            ),
            cover_index=cover_index,
            pages=len(order),
            input_bytes=input_bytes,
        )

    temporary_directory: tempfile.TemporaryDirectory | None = None
    try:
        processed_images: list[ImageInfo] = []
        for output_index, original_index in enumerate(order, start=1):
            _raise_if_cancelled(cancel)
            source = original.images[original_index]
            with Image.open(source.source) as opened:
                opened.load()
                transformed = apply_processing(opened, processing)
                unchanged = images_have_identical_pixels(opened, transformed)
            try:
                if unchanged:
                    # Processing was enabled but produced no pixel change on
                    # this page. Keep its original compressed bytes instead of
                    # re-encoding; this also avoids any lossy recompression.
                    processed_images.append(source)
                else:
                    encoded = encode_processed_image(
                        transformed, processing, source.format
                    )
                    if temporary_directory is None:
                        temporary_directory = tempfile.TemporaryDirectory(
                            prefix="komi-processed-"
                        )
                    processed_path = (
                        Path(temporary_directory.name)
                        / f"page_{output_index:05d}.{encoded.extension}"
                    )
                    processed_path.write_bytes(encoded.data)
                    processed_images.append(
                        ImageInfo(
                            source=processed_path,
                            format=encoded.format,
                            width=transformed.width,
                            height=transformed.height,
                            byte_size=len(encoded.data),
                            chapter=source.chapter,
                        )
                    )
            finally:
                transformed.close()
            _raise_if_cancelled(cancel)
        return _PreparedExportVolume(
            volume=Volume(
                directory=original.directory,
                images=tuple(processed_images),
            ),
            cover_index=cover_index,
            pages=len(processed_images),
            input_bytes=input_bytes,
            temporary_directory=temporary_directory,
        )
    except BaseException:
        if temporary_directory is not None:
            temporary_directory.cleanup()
        raise


def _verification_pairs(
    volume: Volume,
    output_format: OutputFormat,
) -> tuple[tuple[Path, str], ...]:
    if output_format is OutputFormat.KEPUB:
        archive_names = image_entry_paths(volume)
    else:
        archive_names = image_entry_names(volume)
    return tuple(
        (image.source, archive_name)
        for image, archive_name in zip(volume.images, archive_names)
    )


def _check_collisions(plans: list[_VolumePlan]) -> None:
    seen: dict[str, _VolumePlan] = {}
    for plan in plans:
        key = plan.destination.name.casefold()
        earlier = seen.get(key)
        if earlier is not None:
            raise OutputCollisionError(
                "Output filename collision: volumes "
                f"{earlier.number} and {plan.number} both map to "
                f"'{plan.destination.name}'. Include {{volume}} in the title template "
                "or choose a different series name.",
                code="convert.output_collision",
                params={
                    "first": earlier.number,
                    "second": plan.number,
                    "name": plan.destination.name,
                },
            )
        seen[key] = plan


def _raise_if_cancelled(cancel: Event | None) -> None:
    if cancel is not None and cancel.is_set():
        raise ConversionCancelled("Conversion cancelled by the user.")


def _validated_source(source: Path) -> Path:
    try:
        source_status = source.stat()
    except FileNotFoundError as exc:
        raise ConversionError(
            f"Input directory does not exist: '{source}'.",
            code="convert.input_missing",
            params={"path": source},
        ) from exc
    except OSError as exc:
        raise ConversionError(
            f"Could not access input directory '{source}': {exc}",
            code="convert.input_access",
            params={"path": source, "message": str(exc)},
        ) from exc
    if not stat.S_ISDIR(source_status.st_mode):
        raise ConversionError(
            f"Input path is not a directory: '{source}'.",
            code="convert.input_not_directory",
            params={"path": source},
        )
    return source.resolve()


def _validated_start_volume(value: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ConversionError(
            "Starting volume must be a positive integer.",
            code="validation.start_volume_integer",
        )
    return value


def _output_format(value: OutputFormat | str) -> OutputFormat:
    try:
        return OutputFormat(value)
    except ValueError as exc:
        raise ConversionError(
            "Format must be 'kepub' or 'cbz'.",
            code="validation.format_choice",
        ) from exc


def _direction(value: ReadingDirection | str) -> ReadingDirection:
    try:
        return ReadingDirection(value)
    except ValueError as exc:
        raise ConversionError(
            "Direction must be 'rtl' or 'ltr'.",
            code="validation.direction_choice",
        ) from exc
