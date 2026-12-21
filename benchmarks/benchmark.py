"""Reproducible synthetic benchmark for lossless KEPUB and CBZ conversion.

The generated pages are deliberately synthetic and are not real manga scans.
Use the numbers as a local reference for overhead and speed, not as a promise
for a real collection. The benchmark writes outside the project by default.
"""

from __future__ import annotations

import argparse
import json
import platform
import random
import sys
import tempfile
import time
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from PIL import Image, ImageDraw  # noqa: E402
from PIL import __version__ as pillow_version  # noqa: E402

from core.archive import verify_images  # noqa: E402
from core.cbz import image_entry_names  # noqa: E402
from core.converter import ConversionOptions, convert  # noqa: E402
from core.kepub import image_entry_paths  # noqa: E402
from core.scanner import scan_volume  # noqa: E402

PAGE_WIDTH = 1200
PAGE_HEIGHT = 1700


def _generate_page(index: int, seed: int) -> Image.Image:
    """Draw one deterministic, manga-like synthetic page with mixed detail."""
    rng = random.Random(seed + index * 7919)
    paper = Image.new("RGB", (PAGE_WIDTH, PAGE_HEIGHT), (247, 245, 240))

    # A small amount of low-frequency paper grain makes PNG compression less
    # trivial than a flat white page without turning this into a memory test.
    grain = Image.effect_noise((PAGE_WIDTH // 2, PAGE_HEIGHT // 2), 20)
    grain = grain.resize((PAGE_WIDTH, PAGE_HEIGHT), Image.Resampling.BICUBIC).convert(
        "RGB"
    )
    image = Image.blend(paper, grain, 0.055)
    draw = ImageDraw.Draw(image)

    ink = (24, 23, 22)
    margin = 46
    gutter = 20
    usable_height = PAGE_HEIGHT - 2 * margin
    bands = rng.randint(3, 5)
    weights = [rng.uniform(0.7, 1.45) for _ in range(bands)]
    weight_total = sum(weights)
    top = margin

    for band_index, weight in enumerate(weights):
        band_height = int(usable_height * weight / weight_total)
        bottom = PAGE_HEIGHT - margin if band_index == bands - 1 else top + band_height
        columns = 2 if rng.random() < 0.32 else 1
        usable_width = PAGE_WIDTH - 2 * margin - gutter * (columns - 1)
        split = rng.uniform(0.38, 0.62) if columns == 2 else 1.0
        left = margin

        for column in range(columns):
            width = int(usable_width * (split if column == 0 else 1.0 - split))
            right = PAGE_WIDTH - margin if column == columns - 1 else left + width
            panel = (left, top, right, bottom)
            tone = rng.randint(224, 250)
            draw.rectangle(
                panel,
                fill=(tone, max(0, tone - 2), max(0, tone - 5)),
                outline=ink,
                width=5,
            )

            # Tonal hatching, angular figures, speech balloons, and small ink
            # marks give both lossy JPEG pages and lossless PNG pages real detail.
            for _ in range(rng.randint(20, 36)):
                x1 = rng.randint(left + 8, max(left + 9, right - 8))
                y1 = rng.randint(top + 8, max(top + 9, bottom - 8))
                x2 = min(right - 4, x1 + rng.randint(15, max(16, width // 3)))
                y2 = min(bottom - 4, y1 + rng.randint(-20, 20))
                gray = rng.randint(55, 190)
                draw.line(
                    (x1, y1, x2, y2), fill=(gray, gray, gray), width=rng.randint(1, 3)
                )

            for _ in range(rng.randint(3, 7)):
                cx = rng.randint(left + 30, max(left + 31, right - 30))
                cy = rng.randint(top + 30, max(top + 31, bottom - 30))
                rx = rng.randint(22, max(23, width // 5))
                ry = rng.randint(18, max(19, min(160, (bottom - top) // 4)))
                gray = rng.randint(30, 95)
                if rng.random() < 0.45:
                    draw.ellipse(
                        (cx - rx, cy - ry, cx + rx, cy + ry),
                        fill=(248, 248, 244),
                        outline=ink,
                        width=4,
                    )
                    for line_index in range(rng.randint(2, 3)):
                        y = cy - ry // 2 + line_index * max(8, ry // 3)
                        draw.line(
                            (cx - rx * 2 // 3, y, cx + rx * 2 // 3, y),
                            fill=(40, 40, 40),
                            width=2,
                        )
                elif rng.random() < 0.5:
                    points = [
                        (cx - rx, cy + ry),
                        (cx + rng.randint(-rx, rx), cy - ry),
                        (cx + rx, cy + ry),
                    ]
                    draw.polygon(points, fill=(gray, gray, gray), outline=ink)
                    draw.line(points + [points[0]], fill=ink, width=3)
                else:
                    draw.rounded_rectangle(
                        (cx - rx, cy - ry, cx + rx, cy + ry),
                        radius=8,
                        fill=(gray, gray, gray),
                        outline=ink,
                        width=3,
                    )

            for _ in range(rng.randint(60, 130)):
                x = rng.randint(left + 5, max(left + 6, right - 5))
                y = rng.randint(top + 5, max(top + 6, bottom - 5))
                radius = rng.randint(1, 3)
                draw.ellipse((x - radius, y - radius, x + radius, y + radius), fill=ink)

            left = right + gutter
        top = bottom + gutter

    # A small page-number block (intentionally not real text).
    draw.rectangle(
        (PAGE_WIDTH - 145, PAGE_HEIGHT - 75, PAGE_WIDTH - 55, PAGE_HEIGHT - 38),
        fill=ink,
    )
    return image


def _create_synthetic_volume(directory: Path, pages: int, seed: int) -> dict[str, int]:
    directory.mkdir(parents=True, exist_ok=True)
    counts = {"JPEG": 0, "PNG": 0}
    for index in range(1, pages + 1):
        image = _generate_page(index, seed)
        if index % 2:
            path = directory / f"{index:04d}.jpg"
            image.save(path, format="JPEG", quality=88)
            counts["JPEG"] += 1
        else:
            path = directory / f"{index:04d}.png"
            image.save(path, format="PNG", compress_level=6)
            counts["PNG"] += 1
        image.close()
    return counts


def _measure_format(
    volume_directory: Path,
    output_directory: Path,
    output_format: str,
    page_count: int,
) -> dict[str, object]:
    started = time.perf_counter()
    report = convert(
        ConversionOptions(
            source=volume_directory,
            series="Benchmark Series",
            author="Synthetic Author",
            language="en",
            output=output_directory,
            output_format=output_format,
            direction="rtl",
        )
    )
    conversion_seconds = time.perf_counter() - started
    result = report.results[0]
    if result.status.value != "converted":
        raise RuntimeError(
            f"Benchmark {output_format} conversion failed: {result.message}"
        )

    volume = scan_volume(volume_directory)
    names = (
        image_entry_paths(volume)
        if output_format == "kepub"
        else image_entry_names(volume)
    )
    pairs = tuple((image.source, name) for image, name in zip(volume.images, names))
    started = time.perf_counter()
    verify_images(result.output_path, pairs)
    verification_seconds = time.perf_counter() - started
    archive_bytes = result.output_path.stat().st_size
    return {
        "archive": result.output_path.name,
        "archive_bytes": archive_bytes,
        "conversion_seconds": round(conversion_seconds, 3),
        "verification_seconds": round(verification_seconds, 3),
        "verified_images": len(pairs),
        "integrity_verified": True,
        "pages": page_count,
        "internal_output_validation": "passed",
        "_path": str(result.output_path),
    }


def _run(work_directory: Path, pages: int, seed: int) -> dict[str, object]:
    generated_started = time.perf_counter()
    volume_directory = work_directory / "source" / "Benchmark Series" / "Tom 01"
    counts = _create_synthetic_volume(volume_directory, pages, seed)
    generation_seconds = time.perf_counter() - generated_started
    volume = scan_volume(volume_directory)
    source_bytes = sum(image.byte_size for image in volume.images)
    if len(volume.images) != pages:
        raise RuntimeError(
            "Generated page count does not match the scanned page count."
        )

    kepub = _measure_format(
        volume_directory, work_directory / "output" / "kepub", "kepub", pages
    )
    cbz = _measure_format(
        volume_directory, work_directory / "output" / "cbz", "cbz", pages
    )
    kepub_bytes = int(kepub["archive_bytes"])
    cbz_bytes = int(cbz["archive_bytes"])
    difference = kepub_bytes - cbz_bytes
    for result in (kepub, cbz):
        result.pop("_path")

    return {
        "notice": (
            "Synthetic locally generated images; not a measurement of real manga scans "
            "or of physical Kobo reading performance."
        ),
        "environment": {
            "python": platform.python_version(),
            "pillow": pillow_version,
            "platform": platform.platform(),
        },
        "parameters": {
            "pages": pages,
            "jpeg_pages": counts["JPEG"],
            "png_pages": counts["PNG"],
            "page_width": PAGE_WIDTH,
            "page_height": PAGE_HEIGHT,
            "seed": seed,
        },
        "source": {
            "pages": len(volume.images),
            "mixed_formats": counts,
            "total_image_bytes": source_bytes,
            "generation_seconds": round(generation_seconds, 3),
        },
        "kepub": {
            **kepub,
            "overhead_vs_source_bytes": kepub_bytes - source_bytes,
            "overhead_vs_source_percent": round(
                (kepub_bytes - source_bytes) / source_bytes * 100, 3
            ),
        },
        "cbz": {
            **cbz,
            "overhead_vs_source_bytes": cbz_bytes - source_bytes,
            "overhead_vs_source_percent": round(
                (cbz_bytes - source_bytes) / source_bytes * 100, 3
            ),
        },
        "kepub_overhead_vs_cbz": {
            "bytes": difference,
            "percent": round(difference / cbz_bytes * 100, 3),
            "explanation": (
                "Extra EPUB structural resources (OPF, navigation, per-page XHTML, "
                "CSS, container) and their ZIP directory entries. Both archives store "
                "the same original image bytes with ZIP_STORED."
            ),
        },
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--pages",
        type=int,
        default=200,
        help="number of synthetic pages (default: 200)",
    )
    parser.add_argument(
        "--seed", type=int, default=1337, help="drawing seed (default: 1337)"
    )
    parser.add_argument(
        "--workdir",
        type=Path,
        help="new or empty directory for generated files and results.json; default is a temporary directory",
    )
    args = parser.parse_args(argv)
    if args.pages < 1:
        parser.error("--pages must be positive")

    temporary_context = None
    if args.workdir is None:
        temporary_context = tempfile.TemporaryDirectory(prefix="komi-benchmark-")
        work_directory = Path(temporary_context.name)
    else:
        work_directory = args.workdir.expanduser().resolve()
        if work_directory.exists() and any(work_directory.iterdir()):
            parser.error("--workdir must be a new or empty directory")
        work_directory.mkdir(parents=True, exist_ok=True)

    try:
        results = _run(work_directory, args.pages, args.seed)
        rendered = json.dumps(results, indent=2, ensure_ascii=True)
        print(rendered)
        if args.workdir is not None:
            results_path = work_directory / "results.json"
            results_path.write_text(rendered + "\n", encoding="utf-8")
            print(f"\nResults written to: {results_path}", file=sys.stderr)
        return 0
    finally:
        if temporary_context is not None:
            temporary_context.cleanup()


if __name__ == "__main__":
    raise SystemExit(main())
