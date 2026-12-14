"""Synthetic, metadata-free persona media fixtures (plan 247 §1).

The bytes are generated in-test with Pillow so no real photo, patient data or
EXIF-bearing asset ever enters the repository. Tests that need an EXIF-bearing
image attach synthetic strings only.
"""

from __future__ import annotations

import base64
import io

from PIL import Image

_FORMATS = {"png": "PNG", "jpeg": "JPEG", "webp": "WEBP"}


def image_bytes(
    mime: str = "png",
    *,
    size: tuple[int, int] = (2, 2),
    color: tuple[int, int, int] = (12, 120, 200),
    exif: bool = False,
    frames: int = 1,
) -> bytes:
    fmt = _FORMATS[mime]
    if frames > 1:
        images = [
            Image.new(
                "RGB",
                size,
                (
                    (color[0] + i * 60) % 256,
                    (color[1] + i * 30) % 256,
                    color[2],
                ),
            )
            for i in range(frames)
        ]
        buffer = io.BytesIO()
        images[0].save(
            buffer,
            format=fmt,
            save_all=True,
            append_images=images[1:],
            **({"duration": 100, "loop": 0} if fmt in {"GIF", "WEBP"} else {}),
        )
        return buffer.getvalue()
    image = Image.new("RGB", size, color)
    buffer = io.BytesIO()
    kwargs = {}
    if exif and fmt in {"JPEG", "WEBP"}:
        exif_obj = Image.Exif()
        exif_obj[0x010F] = "SyntheticCamera"
        exif_obj[0x0110] = "SyntheticModel"
        exif_obj[0x0112] = 1
        kwargs["exif"] = exif_obj.tobytes()
    image.save(buffer, format=fmt, **kwargs)
    return buffer.getvalue()


def data_url(mime: str = "png", **kwargs) -> str:
    raw = image_bytes(mime, **kwargs)
    return f"data:image/{mime};base64,{base64.b64encode(raw).decode('ascii')}"


def decode_data_url(url: str) -> bytes:
    return base64.b64decode(url.split(",", 1)[1])
