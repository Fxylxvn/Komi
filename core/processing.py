"""Shared, deterministic page processing for live previews and processed exports."""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass, fields

from PIL import Image, ImageChops, ImageEnhance, ImageOps

from .errors import KomiError
from .i18n import translate


@dataclass(frozen=True)
class ProcessingSettings:
    """Volume-wide image processing parameters.

    Neutral defaults mean processing is disabled. Values are validated when a
    settings object is created, so previews and exports can share one pipeline.
    """

    auto_crop: bool = False
    auto_crop_tolerance: int = 12
    auto_crop_safety: int = 4
    crop_top: float = 0.0
    crop_bottom: float = 0.0
    crop_left: float = 0.0
    crop_right: float = 0.0
    brightness: float = 1.0
    contrast: float = 1.0
    gamma: float = 1.0
    sharpness: float = 1.0
    grayscale: bool = False
    output_margin: float = 0.0

    def __post_init__(self) -> None:
        _validate_and_normalize(self)

    def __getstate__(self) -> dict[str, object]:
        return self.to_dict()

    def to_dict(self) -> dict[str, object]:
        return asdict(self)

    @property
    def enabled(self) -> bool:
        """Whether any active parameter changes the original page pixels."""
        return (
            self.auto_crop
            or any((self.crop_top, self.crop_bottom, self.crop_left, self.crop_right))
            or self.brightness != 1.0
            or self.contrast != 1.0
            or self.gamma != 1.0
            or self.sharpness != 1.0
            or self.grayscale
            or self.output_margin > 0.0
        )

    @classmethod
    def from_dict(cls, data: object) -> "ProcessingSettings":
        """Validate an untrusted JSON object and build processing settings."""
        if not isinstance(data, dict):
            raise _processing_error("processing.error.invalid_payload")
        known = {item.name for item in fields(cls)}
        unknown = sorted(str(key) for key in data if key not in known)
        if unknown:
            raise _processing_error(
                "processing.error.unknown_field", field_key="", field=unknown[0]
            )
        values: dict[str, object] = {}
        for item in fields(cls):
            name = item.name
            if name not in data:
                continue
            value = data[name]
            if name in _BOOLEAN_FIELDS:
                if type(value) is not bool:
                    raise _processing_error(
                        "processing.error.not_boolean",
                        field_key=f"processing.field.{name}",
                    )
                values[name] = value
            elif name in _INTEGER_FIELDS:
                if isinstance(value, bool) or not isinstance(value, (int, float)):
                    raise _processing_error(
                        "processing.error.not_number",
                        field_key=f"processing.field.{name}",
                    )
                if not math.isfinite(float(value)):
                    raise _processing_error(
                        "processing.error.not_number",
                        field_key=f"processing.field.{name}",
                    )
                if float(value) != int(value):
                    raise _processing_error(
                        "processing.error.whole_number",
                        field_key=f"processing.field.{name}",
                    )
                values[name] = int(value)
            else:
                if isinstance(value, bool) or not isinstance(value, (int, float)):
                    raise _processing_error(
                        "processing.error.not_number",
                        field_key=f"processing.field.{name}",
                    )
                if not math.isfinite(float(value)):
                    raise _processing_error(
                        "processing.error.not_number",
                        field_key=f"processing.field.{name}",
                    )
                values[name] = float(value)
        return cls(**values)


class ProcessingError(KomiError):
    """Raised when processing parameters are malformed or out of range."""

    def localized(self, language: str = "en") -> str:
        params = dict(self.params)
        if self.code is not None and params.get("field_key"):
            params["field"] = translate(language, str(params["field_key"]))
        if self.code is not None:
            return translate(language, self.code, **params)
        return str(self)


_BOOLEAN_FIELDS = frozenset({"auto_crop", "grayscale"})
_INTEGER_FIELDS = frozenset({"auto_crop_tolerance", "auto_crop_safety"})
_RANGES: dict[str, tuple[float, float]] = {
    "auto_crop_tolerance": (0.0, 100.0),
    "auto_crop_safety": (0.0, 100.0),
    "crop_top": (0.0, 95.0),
    "crop_bottom": (0.0, 95.0),
    "crop_left": (0.0, 95.0),
    "crop_right": (0.0, 95.0),
    "brightness": (0.5, 1.5),
    "contrast": (0.5, 1.5),
    "gamma": (0.2, 3.0),
    "sharpness": (0.0, 2.0),
    "output_margin": (0.0, 20.0),
}


def _processing_error(code: str, **params: object) -> ProcessingError:
    english_params = dict(params)
    if params.get("field_key"):
        english_params["field"] = translate("en", str(params["field_key"]))
    elif params.get("field_key") == "":
        english_params["field"] = str(params.get("field", ""))
    return ProcessingError(
        translate("en", code, **english_params), code=code, params=params
    )


def _validate_and_normalize(settings: ProcessingSettings) -> None:
    for name in _BOOLEAN_FIELDS:
        if type(getattr(settings, name)) is not bool:
            raise _processing_error(
                "processing.error.not_boolean", field_key=f"processing.field.{name}"
            )
    for name, (minimum, maximum) in _RANGES.items():
        value = getattr(settings, name)
        field_key = f"processing.field.{name}"
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise _processing_error("processing.error.not_number", field_key=field_key)
        if not math.isfinite(float(value)):
            raise _processing_error("processing.error.not_number", field_key=field_key)
        if name in _INTEGER_FIELDS and float(value) != int(value):
            raise _processing_error(
                "processing.error.whole_number", field_key=field_key
            )
        if not minimum <= float(value) <= maximum:
            raise _processing_error(
                "processing.error.out_of_range",
                field_key=field_key,
                min=_format_limit(minimum),
                max=_format_limit(maximum),
            )
        object.__setattr__(
            settings, name, int(value) if name in _INTEGER_FIELDS else float(value)
        )
    if settings.crop_left + settings.crop_right >= 100.0:
        raise _processing_error("processing.error.crop_horizontal")
    if settings.crop_top + settings.crop_bottom >= 100.0:
        raise _processing_error("processing.error.crop_vertical")


def _format_limit(value: float) -> str:
    return str(int(value)) if float(value).is_integer() else f"{value:g}"


def apply_processing(image: Image.Image, settings: ProcessingSettings) -> Image.Image:
    """Apply one volume's processing settings to one already-open page.

    Geometry is applied first: manual percentage crop, then per-page automatic
    margin detection (when enabled), then tone adjustments, grayscale,
    sharpness, and finally optional uniform output margin. The same function
    is used for editor previews and full-volume export.
    """
    if not settings.enabled:
        return image.copy()

    has_alpha = image.mode in ("RGBA", "LA", "PA") or "transparency" in image.info
    source_is_gray = image.mode in ("L", "LA")
    if has_alpha:
        rgba = image.convert("RGBA")
        alpha: Image.Image | None = rgba.getchannel("A")
        color = (
            image.convert("LA").convert("L") if source_is_gray else rgba.convert("RGB")
        )
    else:
        alpha = None
        color = image.convert("L") if source_is_gray else image.convert("RGB")

    box = _manual_crop_box(color.size, settings)
    if box != (0, 0, color.width, color.height):
        color = color.crop(box)
        if alpha is not None:
            alpha = alpha.crop(box)

    if settings.auto_crop:
        auto_box = _automatic_content_box(color, alpha, settings)
        if auto_box is not None and auto_box != (0, 0, color.width, color.height):
            color = color.crop(auto_box)
            if alpha is not None:
                alpha = alpha.crop(auto_box)

    if settings.brightness != 1.0:
        color = ImageEnhance.Brightness(color).enhance(settings.brightness)
    if settings.contrast != 1.0:
        color = ImageEnhance.Contrast(color).enhance(settings.contrast)
    if settings.gamma != 1.0:
        color = color.point(_gamma_table(settings.gamma, color.mode))
    if settings.grayscale and color.mode != "L":
        color = ImageOps.grayscale(color)
    if settings.sharpness != 1.0:
        color = ImageEnhance.Sharpness(color).enhance(settings.sharpness)

    if settings.output_margin > 0.0:
        margin = int(
            round(max(color.width, color.height) * settings.output_margin / 100.0)
        )
        if margin > 0:
            fill = 255 if color.mode == "L" else (255, 255, 255)
            color = ImageOps.expand(color, border=margin, fill=fill)
            if alpha is not None:
                alpha = ImageOps.expand(alpha, border=margin, fill=255)

    if alpha is not None:
        result = color.convert("LA" if color.mode == "L" else "RGBA")
        result.putalpha(alpha)
        return result
    return color


def _manual_crop_box(
    size: tuple[int, int], settings: ProcessingSettings
) -> tuple[int, int, int, int]:
    width, height = size
    left = min(width - 1, max(0, int(round(width * settings.crop_left / 100.0))))
    right = min(
        width - 1 - left, max(0, int(round(width * settings.crop_right / 100.0)))
    )
    top = min(height - 1, max(0, int(round(height * settings.crop_top / 100.0))))
    bottom = min(
        height - 1 - top, max(0, int(round(height * settings.crop_bottom / 100.0)))
    )
    return left, top, width - right, height - bottom


def _automatic_content_box(
    color: Image.Image,
    alpha: Image.Image | None,
    settings: ProcessingSettings,
) -> tuple[int, int, int, int] | None:
    rgb = color.convert("RGB")
    if alpha is not None:
        base = Image.new("RGB", rgb.size, (255, 255, 255))
        base.paste(rgb, mask=alpha)
        rgb = base
    box = detect_content_box(
        rgb, settings.auto_crop_tolerance, settings.auto_crop_safety
    )
    return box


def detect_content_box(
    image: Image.Image, tolerance: int, safety_margin: int
) -> tuple[int, int, int, int] | None:
    """Find non-background pixels relative to a median sampled border colour."""
    rgb = image.convert("RGB")
    width, height = rgb.size
    step = max(1, min(width, height) // 200)
    samples: list[tuple[int, int, int]] = []
    for x in range(0, width, step):
        samples.append(rgb.getpixel((x, 0)))
        samples.append(rgb.getpixel((x, height - 1)))
    for y in range(0, height, step):
        samples.append(rgb.getpixel((0, y)))
        samples.append(rgb.getpixel((width - 1, y)))
    background = tuple(
        sorted(sample[channel] for sample in samples)[len(samples) // 2]
        for channel in range(3)
    )
    difference = ImageChops.difference(rgb, Image.new("RGB", rgb.size, background))
    threshold = max(0, min(255, int(round(tolerance * 255 / 100.0))))
    mask: Image.Image | None = None
    for channel in difference.split():
        channel_mask = channel.point(
            lambda value, limit=threshold: 255 if value > limit else 0
        )
        mask = channel_mask if mask is None else ImageChops.lighter(mask, channel_mask)
    if mask is None:
        return None
    bbox = mask.getbbox()
    if bbox is None:
        return None
    x0, y0, x1, y1 = bbox
    safety = max(0, int(safety_margin))
    return (
        max(0, x0 - safety),
        max(0, y0 - safety),
        min(width, x1 + safety),
        min(height, y1 + safety),
    )


def _gamma_table(gamma: float, mode: str) -> list[int]:
    table = [
        max(0, min(255, int(round(255 * ((index / 255.0) ** (1.0 / gamma))))))
        for index in range(256)
    ]
    return table * 3 if mode == "RGB" else table
