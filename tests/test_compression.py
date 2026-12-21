"""v0.2.1 compression policy, lossless pixel, and mode-preservation tests."""

from __future__ import annotations

from io import BytesIO

import pytest
from PIL import Image, ImageDraw

from core.processing import (
    COMPRESSION_FORMATS,
    COMPRESSION_MODES,
    EncodedImage,
    ProcessingError,
    ProcessingSettings,
    apply_processing,
    encode_processed_image,
    images_have_identical_pixels,
    output_format_for,
)


def _patterned_image(size: tuple[int, int] = (180, 240)) -> Image.Image:
    image = Image.new("RGB", size, (232, 226, 214))
    draw = ImageDraw.Draw(image)
    for index in range(0, size[0] + size[1], 7):
        draw.line(
            (index, 0, index - size[1], size[1]),
            fill=(30 + index % 180, 60, 100 + index % 90),
            width=1,
        )
    draw.rectangle(
        (24, 30, 155, 100), fill=(190, 70, 45), outline=(15, 15, 15), width=3
    )
    draw.ellipse((60, 125, 150, 215), fill=(40, 135, 95), outline=(10, 10, 10), width=2)
    return image


def _decode(encoded: EncodedImage) -> Image.Image:
    image = Image.open(BytesIO(encoded.data))
    image.load()
    return image


def _old_png(image: Image.Image, compress_level: int = 6) -> bytes:
    buffer = BytesIO()
    image.save(buffer, format="PNG", compress_level=compress_level)
    return buffer.getvalue()


def test_defaults_are_lossless_png_and_compression_alone_is_not_active_processing() -> (
    None
):
    defaults = ProcessingSettings()

    assert COMPRESSION_MODES == ("lossless", "smart", "custom")
    assert COMPRESSION_FORMATS == ("png", "jpeg")
    assert defaults.compression_mode == "lossless"
    assert defaults.custom_format == "png"
    assert defaults.jpeg_quality == 95
    assert defaults.enabled is False
    assert defaults.customized is False
    assert ProcessingSettings(compression_mode="smart").enabled is False
    assert ProcessingSettings(compression_mode="smart").customized is True
    assert (
        ProcessingSettings(
            compression_mode="custom", custom_format="jpeg", jpeg_quality=80
        ).enabled
        is False
    )
    # Existing constructor callers keep the previous behavior and defaults.
    assert (
        ProcessingSettings(brightness=1.1).to_dict()["compression_mode"] == "lossless"
    )
    assert ProcessingSettings.from_dict(defaults.to_dict()) == defaults


@pytest.mark.parametrize(
    ("payload", "code"),
    [
        ({"compression_mode": "zip"}, "processing.error.choice"),
        ({"compression_mode": None}, "processing.error.choice"),
        ({"compression_mode": True}, "processing.error.choice"),
        ({"custom_format": "webp"}, "processing.error.choice"),
        ({"custom_format": 1}, "processing.error.choice"),
        ({"jpeg_quality": 49}, "processing.error.out_of_range"),
        ({"jpeg_quality": 101}, "processing.error.out_of_range"),
        ({"jpeg_quality": 88.5}, "processing.error.whole_number"),
        ({"jpeg_quality": True}, "processing.error.not_number"),
        ({"jpeg_quality": "90"}, "processing.error.not_number"),
    ],
)
def test_compression_choices_and_jpeg_quality_are_validated(payload, code: str) -> None:
    with pytest.raises(ProcessingError) as caught:
        ProcessingSettings.from_dict(payload)

    assert caught.value.code == code
    assert str(caught.value)


def test_compression_choice_error_is_localized_and_lists_valid_values() -> None:
    with pytest.raises(ProcessingError) as caught:
        ProcessingSettings.from_dict({"compression_mode": "invalid"})

    english = caught.value.localized("en")
    polish = caught.value.localized("pl")
    assert "Compression" in english and "lossless, smart, custom" in english
    assert "Kompresja" in polish and "lossless, smart, custom" in polish
    assert english != polish


def test_output_format_policy_for_all_three_modes() -> None:
    lossless = ProcessingSettings()
    smart = ProcessingSettings(compression_mode="smart")
    custom_png = ProcessingSettings(compression_mode="custom", custom_format="png")
    custom_jpeg = ProcessingSettings(
        compression_mode="custom", custom_format="jpeg", jpeg_quality=72
    )

    assert output_format_for(lossless, "JPEG") == "PNG"
    assert output_format_for(lossless, "PNG") == "PNG"
    assert output_format_for(smart, "JPEG") == "JPEG"
    assert output_format_for(smart, "PNG") == "PNG"
    assert output_format_for(custom_png, "JPEG") == "PNG"
    assert output_format_for(custom_png, "PNG") == "PNG"
    assert output_format_for(custom_jpeg, "JPEG") == "JPEG"
    assert output_format_for(custom_jpeg, "PNG") == "JPEG"


def test_lossless_png_is_optimized_and_decodes_to_exact_processed_pixels() -> None:
    source = _patterned_image()
    processed = apply_processing(
        source, ProcessingSettings(sharpness=1.6, gamma=1.12, crop_left=2)
    )
    try:
        encoded = encode_processed_image(processed, ProcessingSettings(), "JPEG")
        assert encoded.format == "PNG" and encoded.extension == "png"
        assert len(encoded.data) <= len(_old_png(processed, 6))
        decoded = _decode(encoded)
        try:
            assert decoded.mode == processed.mode
            assert decoded.size == processed.size
            assert decoded.tobytes() == processed.tobytes()
        finally:
            decoded.close()
    finally:
        processed.close()
        source.close()


def test_optimized_lossless_encoding_saves_space_on_a_noisy_color_page() -> None:
    image = Image.effect_noise((320, 420), 55).convert("RGB")
    draw = ImageDraw.Draw(image)
    draw.rectangle((50, 60, 260, 180), fill=(180, 40, 40))
    old = _old_png(image, 6)
    encoded = encode_processed_image(image, ProcessingSettings(), "PNG")
    decoded = _decode(encoded)
    try:
        assert len(encoded.data) < len(old)
        assert decoded.mode == "RGB" and decoded.tobytes() == image.tobytes()
    finally:
        decoded.close()
        image.close()


def test_grayscale_equivalent_rgb_and_palette_images_do_not_expand_to_rgb() -> None:
    gray = Image.new("L", (96, 128), 220)
    draw = ImageDraw.Draw(gray)
    draw.rectangle((15, 25, 80, 100), fill=25)
    draw.ellipse((30, 40, 65, 95), fill=140)
    rgb_gray = gray.convert("RGB")
    palette_gray = gray.convert("P", palette=Image.Palette.ADAPTIVE, colors=256)
    settings = ProcessingSettings(brightness=1.1, crop_left=5)

    from_rgb = apply_processing(rgb_gray, settings)
    from_palette = apply_processing(palette_gray, settings)
    try:
        assert from_rgb.mode == "L"
        assert from_palette.mode == "L"
        assert from_rgb.getpixel((0, 0)) > 220
        encoded = encode_processed_image(from_palette, ProcessingSettings(), "PNG")
        decoded = _decode(encoded)
        try:
            assert decoded.mode == "L"
            assert decoded.tobytes() == from_palette.tobytes()
        finally:
            decoded.close()
    finally:
        from_rgb.close()
        from_palette.close()
        rgb_gray.close()
        palette_gray.close()
        gray.close()


def test_opaque_alpha_is_dropped_but_real_transparency_is_retained() -> None:
    opaque = Image.new("RGBA", (64, 80), (120, 80, 60, 255))
    ImageDraw.Draw(opaque).rectangle((5, 8, 45, 50), fill=(20, 190, 80, 255))
    transparent = Image.new("RGBA", (64, 80), (120, 80, 60, 100))
    settings = ProcessingSettings(brightness=1.1)
    opaque_result = apply_processing(opaque, settings)
    transparent_result = apply_processing(transparent, settings)

    try:
        assert opaque_result.mode == "RGB"
        assert transparent_result.mode == "RGBA"
        assert transparent_result.getpixel((0, 0))[3] == 100
        encoded = encode_processed_image(opaque_result, ProcessingSettings(), "PNG")
        decoded = _decode(encoded)
        try:
            assert decoded.mode == "RGB"
            assert decoded.tobytes() == opaque_result.tobytes()
        finally:
            decoded.close()
    finally:
        opaque_result.close()
        transparent_result.close()
        opaque.close()
        transparent.close()


def test_alpha_removed_by_cropping_is_not_reintroduced_in_png() -> None:
    source = Image.new("RGBA", (100, 100), (0, 0, 0, 0))
    ImageDraw.Draw(source).rectangle((0, 0, 69, 69), fill=(180, 110, 50, 255))

    result = apply_processing(source, ProcessingSettings(crop_right=30, crop_bottom=30))
    try:
        assert result.mode == "RGB"
        assert result.size == (70, 70)
        decoded = _decode(encode_processed_image(result, ProcessingSettings(), "PNG"))
        try:
            assert decoded.mode == "RGB"
            assert decoded.tobytes() == result.tobytes()
        finally:
            decoded.close()
    finally:
        result.close()
        source.close()


def test_binary_grayscale_stays_one_bit_in_lossless_png() -> None:
    source = Image.new("L", (40, 40), 0)
    ImageDraw.Draw(source).rectangle((8, 8, 31, 31), fill=255)
    result = apply_processing(source, ProcessingSettings(crop_left=10))
    try:
        assert result.mode == "L"
        assert set(result.tobytes()) == {0, 255}
        encoded = encode_processed_image(result, ProcessingSettings(), "PNG")
        decoded = _decode(encoded)
        try:
            assert decoded.mode == "1"
            assert decoded.convert("L").tobytes() == result.tobytes()
        finally:
            decoded.close()
    finally:
        result.close()
        source.close()


def test_smart_mode_keeps_jpeg_source_as_quality_95_jpeg_and_png_as_optimized_png() -> (
    None
):
    jpeg_source = _patterned_image()
    png_source = _patterned_image()
    settings = ProcessingSettings(compression_mode="smart", brightness=1.05)
    jpeg_processed = apply_processing(jpeg_source, settings)
    png_processed = apply_processing(png_source, settings)

    try:
        smart_jpeg = encode_processed_image(jpeg_processed, settings, "JPEG")
        expected_buffer = BytesIO()
        jpeg_processed.save(
            expected_buffer, format="JPEG", quality=95, optimize=True, subsampling=0
        )
        assert smart_jpeg.format == "JPEG" and smart_jpeg.extension == "jpg"
        assert smart_jpeg.data == expected_buffer.getvalue()
        assert smart_jpeg.data.startswith(b"\xff\xd8")
        decoded = _decode(smart_jpeg)
        try:
            assert decoded.format == "JPEG" and decoded.size == jpeg_processed.size
            assert decoded.tobytes() != jpeg_processed.tobytes()
        finally:
            decoded.close()

        smart_png = encode_processed_image(png_processed, settings, "PNG")
        assert smart_png.format == "PNG" and smart_png.data.startswith(b"\x89PNG")
        decoded = _decode(smart_png)
        try:
            assert decoded.tobytes() == png_processed.tobytes()
        finally:
            decoded.close()
    finally:
        jpeg_processed.close()
        png_processed.close()
        jpeg_source.close()
        png_source.close()


def test_custom_format_and_quality_control_the_lossy_output() -> None:
    source = _patterned_image()
    processed = apply_processing(source, ProcessingSettings(brightness=1.1))
    try:
        low = ProcessingSettings(
            compression_mode="custom", custom_format="jpeg", jpeg_quality=60
        )
        high = ProcessingSettings(
            compression_mode="custom", custom_format="jpeg", jpeg_quality=95
        )
        low_encoded = encode_processed_image(processed, low, "PNG")
        high_encoded = encode_processed_image(processed, high, "PNG")
        expected_low = BytesIO()
        processed.save(
            expected_low, format="JPEG", quality=60, optimize=True, subsampling=0
        )
        assert low_encoded.format == "JPEG"
        assert low_encoded.data == expected_low.getvalue()
        assert len(low_encoded.data) < len(high_encoded.data)

        custom_png = ProcessingSettings(compression_mode="custom", custom_format="png")
        png_encoded = encode_processed_image(processed, custom_png, "JPEG")
        decoded_png = _decode(png_encoded)
        try:
            assert png_encoded.format == "PNG"
            assert decoded_png.tobytes() == processed.tobytes()
        finally:
            decoded_png.close()

        custom_jpeg = ProcessingSettings(
            compression_mode="custom", custom_format="jpeg", jpeg_quality=80
        )
        jpeg_encoded = encode_processed_image(processed, custom_jpeg, "PNG")
        assert jpeg_encoded.format == "JPEG"
    finally:
        processed.close()
        source.close()


def test_custom_jpeg_flattens_alpha_onto_white_only_for_lossy_output() -> None:
    source = Image.new("RGBA", (80, 80), (0, 0, 0, 0))
    ImageDraw.Draw(source).rectangle((30, 30, 55, 55), fill=(20, 40, 180, 255))
    settings = ProcessingSettings(
        compression_mode="custom",
        custom_format="jpeg",
        jpeg_quality=95,
        crop_left=0,
        brightness=1.0,
    )
    try:
        encoded = encode_processed_image(source, settings, "PNG")
        assert encoded.format == "JPEG"
        decoded = _decode(encoded)
        try:
            assert decoded.mode == "RGB"
            corner = decoded.getpixel((2, 2))
            assert min(corner) > 235  # transparent background was flattened to white
            center = decoded.getpixel((40, 40))
            assert center[2] > center[0] + 80
        finally:
            decoded.close()
    finally:
        source.close()


def test_no_op_detection_requires_same_mode_size_and_exact_samples() -> None:
    image = _patterned_image()
    same = image.copy()
    different = image.copy()
    different.putpixel((0, 0), (1, 2, 3))
    try:
        assert images_have_identical_pixels(image, same) is True
        assert images_have_identical_pixels(image, different) is False
        assert images_have_identical_pixels(image, image.convert("RGBA")) is False
        assert images_have_identical_pixels(image, image.resize((90, 120))) is False
    finally:
        same.close()
        different.close()
        image.close()


def test_auto_crop_no_op_keeps_original_l_image_for_passthrough_decision() -> None:
    # A white margin on every side: automatic crop actually changes geometry.
    with_margin = Image.new("RGB", (80, 80), "white")
    ImageDraw.Draw(with_margin).rectangle((20, 20, 59, 59), fill="black")
    cropped = apply_processing(with_margin, ProcessingSettings(auto_crop=True))
    # A full-bleed noisy page has no uniform margin: enabled processing is a no-op.
    full_bleed = Image.effect_noise((80, 80), 35).convert("L")
    unchanged = apply_processing(
        full_bleed,
        ProcessingSettings(auto_crop=True, auto_crop_tolerance=0, auto_crop_safety=0),
    )
    try:
        assert cropped.size == (
            48,
            48,
        )  # 40px content plus the default 4px safety margin
        assert cropped.mode == "L"
        assert images_have_identical_pixels(with_margin, cropped) is False
        assert unchanged.mode == full_bleed.mode
        assert images_have_identical_pixels(full_bleed, unchanged) is True
    finally:
        cropped.close()
        unchanged.close()
        with_margin.close()
        full_bleed.close()
