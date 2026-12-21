"""Regression tests for the shared lossless page-processing pipeline."""

from __future__ import annotations

import math

import pytest
from PIL import Image, ImageDraw

from core.processing import (
    ProcessingError,
    ProcessingSettings,
    apply_processing,
    detect_content_box,
)


def _patterned_image(size: tuple[int, int] = (120, 160)) -> Image.Image:
    image = Image.new("RGB", size, (245, 245, 240))
    draw = ImageDraw.Draw(image)
    draw.rectangle((20, 28, 99, 131), fill=(70, 95, 120))
    draw.rectangle((40, 60, 70, 100), fill=(205, 120, 75))
    draw.line((20, 28, 99, 131), fill=(15, 15, 15), width=2)
    return image


def test_neutral_defaults_disable_processing_and_only_active_fields_enable_it() -> None:
    neutral = ProcessingSettings()

    assert neutral.enabled is False
    assert neutral.auto_crop is False
    assert neutral.grayscale is False
    assert (
        neutral.brightness
        == neutral.contrast
        == neutral.gamma
        == neutral.sharpness
        == 1.0
    )
    assert neutral.crop_top == neutral.crop_bottom == 0.0
    assert neutral.output_margin == 0.0
    # Inactive auto-crop tuning alone does not alter any exported pixels.
    assert (
        ProcessingSettings(auto_crop_tolerance=55, auto_crop_safety=12).enabled is False
    )

    active_variants = [
        {"auto_crop": True},
        {"grayscale": True},
        {"crop_top": 0.5},
        {"crop_bottom": 0.5},
        {"crop_left": 0.5},
        {"crop_right": 0.5},
        {"brightness": 1.05},
        {"contrast": 0.95},
        {"gamma": 1.1},
        {"sharpness": 1.05},
        {"output_margin": 0.5},
    ]
    assert all(ProcessingSettings(**variant).enabled for variant in active_variants)


@pytest.mark.parametrize(
    ("payload", "code"),
    [
        ([], "processing.error.invalid_payload"),
        ("text", "processing.error.invalid_payload"),
        ({"unknown": 1}, "processing.error.unknown_field"),
        ({"auto_crop": 1}, "processing.error.not_boolean"),
        ({"grayscale": "yes"}, "processing.error.not_boolean"),
        ({"auto_crop_tolerance": True}, "processing.error.not_number"),
        ({"auto_crop_safety": float("nan")}, "processing.error.not_number"),
        ({"auto_crop_tolerance": 2.5}, "processing.error.whole_number"),
        ({"brightness": "1.1"}, "processing.error.not_number"),
        ({"brightness": float("inf")}, "processing.error.not_number"),
        ({"brightness": 0.4}, "processing.error.out_of_range"),
        ({"contrast": 1.51}, "processing.error.out_of_range"),
        ({"gamma": 0.1}, "processing.error.out_of_range"),
        ({"sharpness": 2.1}, "processing.error.out_of_range"),
        ({"output_margin": 20.5}, "processing.error.out_of_range"),
        ({"crop_top": 96}, "processing.error.out_of_range"),
        ({"auto_crop_tolerance": -1}, "processing.error.out_of_range"),
        ({"crop_top": 50, "crop_bottom": 50}, "processing.error.crop_vertical"),
        ({"crop_left": 55, "crop_right": 55}, "processing.error.crop_horizontal"),
    ],
)
def test_from_dict_rejects_malformed_or_out_of_range_values(payload, code: str) -> None:
    with pytest.raises(ProcessingError) as caught:
        ProcessingSettings.from_dict(payload)

    assert caught.value.code == code
    assert str(caught.value)


def test_processing_validation_messages_are_localized_with_field_labels() -> None:
    with pytest.raises(ProcessingError) as caught:
        ProcessingSettings.from_dict({"brightness": 9})

    english = caught.value.localized("en")
    polish = caught.value.localized("pl")
    assert "Brightness" in english and "1.5" in english
    assert "Jasność" in polish and "1.5" in polish
    assert polish != english


def test_from_dict_round_trips_and_fills_missing_fields_from_defaults() -> None:
    settings = ProcessingSettings(
        auto_crop=True,
        auto_crop_tolerance=17,
        auto_crop_safety=9,
        crop_top=1.5,
        crop_bottom=2.0,
        crop_left=3.25,
        crop_right=4.0,
        brightness=1.12,
        contrast=0.92,
        gamma=1.37,
        sharpness=1.4,
        grayscale=True,
        output_margin=3.5,
    )

    assert ProcessingSettings.from_dict(settings.to_dict()) == settings
    partial = ProcessingSettings.from_dict({"brightness": 1.1})
    assert partial.brightness == 1.1
    assert partial.gamma == 1.0
    assert partial.auto_crop is False
    assert set(partial.to_dict()) == set(ProcessingSettings().to_dict())


def test_manual_crop_and_output_margin_use_independent_percentages() -> None:
    image = Image.new("RGB", (200, 100), (25, 80, 140))
    settings = ProcessingSettings(
        crop_left=10,
        crop_right=20,
        crop_top=10,
        crop_bottom=20,
        output_margin=5,
    )

    result = apply_processing(image, settings)

    # 200x100 -> 140x70, then a uniform 5% of the 140px longest side = 7px.
    assert result.size == (154, 84)
    assert result.getpixel((0, 0)) == (255, 255, 255)
    assert result.getpixel((6, 6)) == (255, 255, 255)
    assert result.getpixel((7, 7)) == (25, 80, 140)
    assert result.getpixel((146, 76)) == (25, 80, 140)
    assert result.getpixel((153, 83)) == (255, 255, 255)
    assert image.size == (200, 100)


def test_automatic_crop_analyzes_each_page_independently_with_one_volume_setting() -> (
    None
):
    first = Image.new("RGB", (200, 300), (250, 250, 250))
    ImageDraw.Draw(first).rectangle((50, 70, 139, 229), fill=(20, 20, 20))
    second = Image.new("RGB", (200, 300), (250, 250, 250))
    ImageDraw.Draw(second).rectangle((10, 20, 59, 89), fill=(20, 20, 20))
    settings = ProcessingSettings(
        auto_crop=True, auto_crop_tolerance=5, auto_crop_safety=0
    )

    first_result = apply_processing(first, settings)
    second_result = apply_processing(second, settings)

    assert detect_content_box(first, 5, 0) == (50, 70, 140, 230)
    assert detect_content_box(second, 5, 0) == (10, 20, 60, 90)
    assert first_result.size == (90, 160)
    assert second_result.size == (50, 70)
    assert first.size == (200, 300) and second.size == (200, 300)


def test_auto_crop_safety_margin_expands_the_detected_box() -> None:
    image = Image.new("RGB", (100, 100), "white")
    ImageDraw.Draw(image).rectangle((30, 30, 59, 69), fill="black")

    tight = apply_processing(
        image,
        ProcessingSettings(auto_crop=True, auto_crop_tolerance=0, auto_crop_safety=0),
    )
    safe = apply_processing(
        image,
        ProcessingSettings(auto_crop=True, auto_crop_tolerance=0, auto_crop_safety=5),
    )

    assert tight.size == (30, 40)
    assert safe.size == (40, 50)
    assert safe.getpixel((0, 0)) == (250, 250, 250) or safe.getpixel((0, 0)) == (
        255,
        255,
        255,
    )


def test_auto_crop_blank_page_is_left_unchanged_and_noise_tolerance_matters() -> None:
    blank = Image.new("RGB", (80, 120), (180, 180, 180))
    assert detect_content_box(blank, 0, 0) is None
    result = apply_processing(
        blank,
        ProcessingSettings(auto_crop=True, auto_crop_tolerance=0, auto_crop_safety=5),
    )
    assert result.size == (80, 120)

    noisy = blank.copy()
    ImageDraw.Draw(noisy).rectangle((30, 40, 49, 79), fill=(200, 200, 200))
    assert detect_content_box(noisy, 20, 0) is None
    assert detect_content_box(noisy, 2, 0) == (30, 40, 50, 80)


def test_transparent_margins_are_auto_cropped_as_background_and_alpha_is_preserved() -> (
    None
):
    image = Image.new("RGBA", (100, 140), (0, 0, 0, 0))
    ImageDraw.Draw(image).rectangle((20, 30, 79, 109), fill=(80, 40, 120, 180))

    result = apply_processing(
        image,
        ProcessingSettings(auto_crop=True, auto_crop_tolerance=2, auto_crop_safety=2),
    )

    assert result.mode == "RGBA"
    assert result.size == (64, 84)
    assert result.getpixel((0, 0))[3] == 0
    assert result.getpixel((32, 42)) == (80, 40, 120, 180)


def test_tone_controls_and_grayscale_use_predictable_neutral_operations() -> None:
    mid = Image.new("RGB", (20, 20), (128, 128, 128))
    brighter = apply_processing(mid, ProcessingSettings(brightness=1.25))
    darker = apply_processing(mid, ProcessingSettings(brightness=0.75))
    gamma_up = apply_processing(mid, ProcessingSettings(gamma=2.0))
    gamma_down = apply_processing(mid, ProcessingSettings(gamma=0.5))
    gray = apply_processing(_patterned_image(), ProcessingSettings(grayscale=True))

    assert brighter.getpixel((0, 0))[0] > 128
    assert darker.getpixel((0, 0))[0] < 128
    assert gamma_up.getpixel((0, 0))[0] > 128
    assert gamma_down.getpixel((0, 0))[0] < 128
    assert gray.mode == "L"
    assert len(set(gray.tobytes())) > 2

    colorful = _patterned_image()
    changed = apply_processing(
        colorful,
        ProcessingSettings(
            contrast=1.2,
            gamma=1.3,
            sharpness=1.5,
            brightness=1.05,
        ),
    )
    assert changed.size == colorful.size
    assert changed.tobytes() != colorful.tobytes()
    assert colorful.getpixel((50, 80)) == (205, 120, 75)


def test_grayscale_and_geometry_preserve_alpha_channel() -> None:
    image = Image.new("RGBA", (80, 100), (0, 0, 0, 0))
    ImageDraw.Draw(image).rectangle((15, 20, 64, 79), fill=(180, 90, 40, 200))

    result = apply_processing(
        image, ProcessingSettings(grayscale=True, crop_left=10, output_margin=5)
    )

    assert result.mode == "LA"
    assert result.getpixel((0, 0))[1] == 255
    assert result.getpixel((5, 10))[1] == 0
    assert result.getpixel((result.width // 2, result.height // 2))[1] == 200
    assert image.mode == "RGBA"


def test_disabled_processing_returns_an_unchanged_copy() -> None:
    image = _patterned_image()

    result = apply_processing(image, ProcessingSettings())

    assert result is not image
    assert result.mode == image.mode and result.size == image.size
    assert result.tobytes() == image.tobytes()
    assert image.getpixel((50, 80)) == (205, 120, 75)


def test_processing_rejects_non_finite_direct_construction() -> None:
    with pytest.raises(ProcessingError) as caught:
        ProcessingSettings(gamma=math.nan)

    assert caught.value.code == "processing.error.not_number"
