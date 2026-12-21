"""Komi entry point: GUI with no arguments, command-line interface otherwise."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from core.converter import (
    ConversionOptions,
    ConversionReport,
    OutputFormat,
    ProgressEvent,
    ProgressStage,
    ReadingDirection,
    ResultStatus,
    convert,
)
from core.errors import KomiError
from core.metadata import DEFAULT_LANGUAGE, DEFAULT_TITLE_TEMPLATE


def build_parser() -> argparse.ArgumentParser:
    """Create the temporary argparse interface."""
    parser = argparse.ArgumentParser(
        prog="komi",
        description=(
            "Komi converts manga folders into lossless Kobo EPUB or CBZ archives. "
            "Source images are never changed."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            '  python main.py "D:\\Manga\\Berserk\\Tom 01" --series "Berserk" '
            '--author "Kentaro Miura" --output "D:\\Komi\\Output"\n'
            '  python main.py "D:\\Manga\\Berserk" --batch --series "Berserk" '
            '--author "Kentaro Miura" --output "D:\\Komi\\Output" --verify\n'
        ),
    )
    parser.add_argument(
        "source",
        type=Path,
        help="volume directory, or the parent directory of volumes with --batch",
    )
    parser.add_argument(
        "--batch",
        action="store_true",
        help="treat immediate subdirectories of source as volumes in natural order",
    )
    parser.add_argument(
        "--series", required=True, help="series name embedded in every book"
    )
    parser.add_argument(
        "--author", required=True, help="author name embedded in every book"
    )
    parser.add_argument(
        "--language",
        default=DEFAULT_LANGUAGE,
        help=f"BCP 47 language tag (default: {DEFAULT_LANGUAGE})",
    )
    parser.add_argument(
        "--start-volume",
        type=int,
        default=1,
        help="volume number for the first selected directory (default: 1)",
    )
    parser.add_argument(
        "--title-template",
        default=DEFAULT_TITLE_TEMPLATE,
        help=(
            "title format using only {series} and {volume}; "
            f"default: {DEFAULT_TITLE_TEMPLATE}"
        ),
    )
    parser.add_argument(
        "--direction",
        choices=("rtl", "ltr"),
        default="rtl",
        help="page progression direction; page order is not reversed (default: rtl)",
    )
    parser.add_argument(
        "--format",
        dest="output_format",
        choices=("kepub", "cbz"),
        default="kepub",
        help="output format (default: kepub)",
    )
    parser.add_argument(
        "--output",
        required=True,
        type=Path,
        help="directory where completed archives are published",
    )
    parser.add_argument(
        "--verify",
        action="store_true",
        help="compare every original image with its archived copy using SHA-256",
    )
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help="replace existing output archives only after a complete validated build",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Launch the desktop GUI without arguments, or run the CLI with arguments."""
    if argv is None:
        argv = sys.argv[1:]
    if not argv:
        from gui import main as gui_main

        return gui_main()

    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")

    args = build_parser().parse_args(argv)
    options = ConversionOptions(
        source=args.source,
        series=args.series,
        author=args.author,
        output=args.output,
        batch=args.batch,
        language=args.language,
        start_volume=args.start_volume,
        title_template=args.title_template,
        direction=ReadingDirection(args.direction),
        output_format=OutputFormat(args.output_format),
        verify=args.verify,
        overwrite=args.overwrite,
    )

    try:
        report = convert(options, progress=_ProgressPrinter())
    except KomiError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print(
            "\nConversion cancelled. Any incomplete temporary archive was removed.",
            file=sys.stderr,
        )
        return 130

    _print_report(report)
    return 1 if report.failed_results else 0


class _ProgressPrinter:
    """Small in-place console progress display, kept outside the engine."""

    def __init__(self) -> None:
        self._status_width = 0

    def __call__(self, event: ProgressEvent) -> None:
        if event.stage is ProgressStage.STARTING:
            self._finish_status()
            print(f"[{event.volume_index}/{event.volume_total}] {event.title}")
            return
        if event.stage in (ProgressStage.CONVERTING, ProgressStage.VERIFYING):
            action = (
                "Converting" if event.stage is ProgressStage.CONVERTING else "Verifying"
            )
            percentage = round(event.progress * 100)
            status = (
                f"  {action}: page {event.current_page}/{event.total_pages} "
                f"({percentage}%)"
            )
            padding = max(0, self._status_width - len(status))
            print(f"\r{status}{' ' * padding}", end="", flush=True)
            self._status_width = len(status)
            return
        self._finish_status()
        if event.stage is ProgressStage.SKIPPED:
            print(f"[{event.volume_index}/{event.volume_total}] {event.title}: skipped")
        elif event.stage is ProgressStage.FAILED:
            print(f"[{event.volume_index}/{event.volume_total}] {event.title}: failed")
        elif event.stage is ProgressStage.CANCELLED:
            print(
                f"[{event.volume_index}/{event.volume_total}] {event.title}: cancelled"
            )

    def _finish_status(self) -> None:
        if self._status_width:
            print(f"\r{' ' * self._status_width}\r", end="", flush=True)
            self._status_width = 0


def _print_report(report: ConversionReport) -> None:
    print("\nResults:")
    for result in report.results:
        if result.status is ResultStatus.CONVERTED:
            label = "Converted"
        elif result.status is ResultStatus.SKIPPED:
            label = "Skipped"
        else:
            label = "Failed"
        print(
            f"  {label} volume {result.volume_number}: {result.output_path.name} "
            f"({result.output_path})"
        )
        if result.status is ResultStatus.CONVERTED:
            difference = result.size_difference_bytes
            percent = (
                f"{difference / result.input_bytes * 100:+.2f}%"
                if result.input_bytes
                else "n/a"
            )
            print(
                f"    Pages: {result.pages}; input images: "
                f"{_format_bytes(result.input_bytes)} ({result.input_bytes:,} bytes); "
                f"archive: {_format_bytes(result.output_bytes)} "
                f"({result.output_bytes:,} bytes)"
            )
            print(
                f"    Size difference: {difference:+,} bytes ({percent}); "
                f"SHA-256 verification: "
                f"{'passed for every image' if result.verified else 'not requested'}"
            )
        elif result.message:
            print(f"    {result.message}")

    print(f"Final output location: {report.output_directory}")
    print(
        f"Total input image size (converted volumes): "
        f"{_format_bytes(report.total_input_bytes)} ({report.total_input_bytes:,} bytes)"
    )
    print(
        f"Total output size (converted volumes): "
        f"{_format_bytes(report.total_output_bytes)} ({report.total_output_bytes:,} bytes)"
    )
    print(
        f"Total size difference (converted volumes): "
        f"{report.total_size_difference_bytes:+,} bytes"
    )
    print(
        f"Converted: {len(report.successful_results)}; "
        f"Skipped: {len(report.skipped_results)}; "
        f"Failed: {len(report.failed_results)}"
    )
    print(f"Total elapsed time: {report.elapsed_seconds:.2f} s")


def _format_bytes(value: int) -> str:
    if abs(value) < 1024:
        return f"{value} B"
    amount = float(value)
    for unit in ("KiB", "MiB", "GiB", "TiB"):
        amount /= 1024
        if abs(amount) < 1024 or unit == "TiB":
            return f"{amount:.2f} {unit}"
    return f"{value} B"


if __name__ == "__main__":
    raise SystemExit(main())
