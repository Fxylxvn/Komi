"""Reproduce the v0.2.1 image-size before/after comparison.

The "before" numbers in processing_size_baseline_v0.2.0.json were captured before
changing production code. This script regenerates the same deterministic source
pages, checks that the new processed pixel values match the captured canonical
RGBA digests, then measures actual v0.2.1 encoder output for several policies.

Run from the repository root:
    .venv/Scripts/python.exe benchmarks/processing_size_benchmark.py
"""

from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path
import sys

from PIL import Image, ImageOps

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from benchmarks.benchmark import _generate_page  # noqa: E402
from core.processing import (  # noqa: E402
    ProcessingSettings,
    apply_processing,
    encode_processed_image,
)

BASELINE = Path(__file__).with_name("processing_size_baseline_v0.2.0.json")
DEFAULT_WORKDIR = ROOT / ".benchmark" / "processing-size-v021"
CATEGORIES = {
    "color_png": ("PNG", "RGB"),
    "gray_png": ("PNG", "L"),
    "color_jpeg": ("JPEG", "RGB"),
    "gray_jpeg": ("JPEG", "L"),
    "gray_stored_as_rgb_png": ("PNG", "RGB"),
    "opaque_rgba_png": ("PNG", "RGBA"),
    "gray_palette_png": ("PNG", "P"),
    "bilevel_png": ("PNG", "1"),
}
POLICIES = {
    "lossless": {"compression_mode": "lossless"},
    "smart": {"compression_mode": "smart"},
    "custom_jpeg95": {
        "compression_mode": "custom",
        "custom_format": "jpeg",
        "jpeg_quality": 95,
    },
    "custom_jpeg85": {
        "compression_mode": "custom",
        "custom_format": "jpeg",
        "jpeg_quality": 85,
    },
}


def _digest(image: Image.Image) -> str:
    return sha256(image.convert("RGBA").tobytes()).hexdigest()


def make_sources(source_root: Path, pages: int) -> None:
    for category, (image_format, mode) in CATEGORIES.items():
        folder = source_root / category
        folder.mkdir(parents=True, exist_ok=True)
        for page in range(1, pages + 1):
            base = _generate_page(page, 20261221)
            if mode == "L":
                image = ImageOps.grayscale(base)
            elif mode == "RGB" and category == "gray_stored_as_rgb_png":
                image = ImageOps.grayscale(base).convert("RGB")
            elif mode == "RGBA":
                image = base.convert("RGBA")
            elif mode == "P":
                image = ImageOps.grayscale(base).convert(
                    "P", palette=Image.Palette.ADAPTIVE, colors=256
                )
            elif mode == "1":
                image = ImageOps.grayscale(base).convert("1", dither=Image.Dither.NONE)
            else:
                image = base.copy()
            destination = folder / f"page {page:02d}.{image_format.lower()}"
            if image_format == "JPEG":
                image.save(destination, format="JPEG", quality=88)
            else:
                image.save(destination, format="PNG", compress_level=6)
            image.close()
            base.close()


def _settings(base: dict, overrides: dict) -> ProcessingSettings:
    return ProcessingSettings.from_dict({**base, **overrides})


def measure(workdir: Path) -> dict:
    baseline = json.loads(BASELINE.read_text(encoding="utf-8"))
    source_root = workdir / "source"
    make_sources(source_root, baseline["pages_per_category"])
    categories: dict[str, dict] = {}
    for category, row in baseline["categories"].items():
        paths = sorted((source_root / category).iterdir())
        assert len(paths) == len(row["pages"]) == baseline["pages_per_category"]
        for path, reference in zip(paths, row["pages"]):
            assert path.stat().st_size == reference["source_bytes"], (
                f"Deterministic source changed: {path}"
            )
        policy_totals = {name: 0 for name in POLICIES}
        observed_modes: dict[str, set[str]] = {name: set() for name in POLICIES}
        for path, reference in zip(paths, row["pages"]):
            with Image.open(path) as opened:
                opened.load()
                for policy, overrides in POLICIES.items():
                    settings = _settings(baseline["settings"], overrides)
                    processed = apply_processing(opened, settings)
                    try:
                        assert (
                            _digest(processed) == reference["processed_rgba_sha256"]
                        ), f"Processed pixel values changed for {path} / {policy}"
                        encoded = encode_processed_image(
                            processed, settings, opened.format
                        )
                        policy_totals[policy] += len(encoded.data)
                        observed_modes[policy].add(processed.mode)
                        if policy in ("lossless", "smart"):
                            destination = (
                                workdir
                                / "after"
                                / policy
                                / category
                                / f"{path.stem}.{encoded.extension}"
                            )
                            destination.parent.mkdir(parents=True, exist_ok=True)
                            destination.write_bytes(encoded.data)
                    finally:
                        processed.close()
        categories[category] = {
            "source_modes": row["source_modes"],
            "total_source_bytes": row["total_source_bytes"],
            "old_v020_png_bytes": row["total_old_png_bytes"],
            "old_processed_modes": row["old_processed_modes"],
            "processed_pixels_equal_to_v020_baseline": True,
            "new": {
                policy: {
                    "image_bytes": policy_totals[policy],
                    "processed_modes": sorted(observed_modes[policy]),
                    "ratio_to_source": round(
                        policy_totals[policy] / row["total_source_bytes"], 4
                    ),
                }
                for policy in POLICIES
            },
        }
    return {
        "description": "Synthetic ImageOps/benchmark pages, 3 per category; image bytes only (no archive wrapper).",
        "before_engine": baseline["engine"],
        "after_version": "0.2.1",
        "settings": baseline["settings"],
        "pages_per_category": baseline["pages_per_category"],
        "categories": categories,
    }


def main() -> None:
    workdir = DEFAULT_WORKDIR
    if len(sys.argv) > 1:
        workdir = Path(sys.argv[1]).resolve()
    result = measure(workdir)
    print(
        f"{'category':26} {'source':>8} {'v0.2.0':>9} {'lossless':>9} {'smart':>9} "
        f"{'cust q95':>9} {'cust q85':>9}"
    )
    for category, row in result["categories"].items():
        new = row["new"]
        print(
            f"{category:26} {row['total_source_bytes'] / 1e6:8.2f} "
            f"{row['old_v020_png_bytes'] / 1e6:9.2f} "
            f"{new['lossless']['image_bytes'] / 1e6:9.2f} "
            f"{new['smart']['image_bytes'] / 1e6:9.2f} "
            f"{new['custom_jpeg95']['image_bytes'] / 1e6:9.2f} "
            f"{new['custom_jpeg85']['image_bytes'] / 1e6:9.2f}"
        )
    print(
        "Processed pixel values equal the captured v0.2.0 RGBA SHA-256 values for every page and policy."
    )
    output = ROOT / "benchmarks" / "processing_size_results_v0.2.1.json"
    output.write_text(
        json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    print(f"Wrote {output.relative_to(ROOT)}; generated files under {workdir}")


if __name__ == "__main__":
    main()
