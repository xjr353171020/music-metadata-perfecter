"""Convert embedded artwork to baseline RGB JPEG, optionally fitting a target size."""

import math
from io import BytesIO

from PIL import Image, ImageOps

FLAC_PICTURE_MIN_JPEG_QUALITY = 70
FLAC_PICTURE_MAX_JPEG_QUALITY = 100


def _flac_picture_header_size(mime: str, description: str) -> int:
    return (
        8 + len(mime.encode("UTF-8"))
        + 4 + len(description.encode("UTF-8"))
        + 20
    )


def _encode_flac_jpeg(image: Image.Image, quality: int, icc_profile: bytes | None) -> bytes:
    output = BytesIO()
    options = {
        "quality": quality,
        "subsampling": 0,
        "optimize": True,
        "progressive": False,
    }
    if icc_profile:
        options["icc_profile"] = icc_profile
    try:
        image.save(output, "JPEG", **options)
    except OSError:
        if not options.get("optimize"):
            raise
        output = BytesIO()
        options["optimize"] = False
        image.save(output, "JPEG", **options)
    return output.getvalue()


def _best_flac_jpeg(image: Image.Image, max_data_size: int, icc_profile: bytes | None):
    best = None
    minimum_quality_data = None
    low = FLAC_PICTURE_MIN_JPEG_QUALITY
    high = FLAC_PICTURE_MAX_JPEG_QUALITY
    while low <= high:
        quality = (low + high) // 2
        candidate = _encode_flac_jpeg(image, quality, icc_profile)
        if quality == FLAC_PICTURE_MIN_JPEG_QUALITY:
            minimum_quality_data = candidate
        if len(candidate) <= max_data_size:
            best = candidate
            low = quality + 1
        else:
            high = quality - 1
    return best, minimum_quality_data


def fit_cover_for_flac(data: bytes, max_block_size: int) -> bytes:
    """Keep the source dimensions when possible and fit the JPEG to FLAC's block limit."""
    source_mime = "image/png" if data.startswith(b"\x89PNG\r\n\x1a\n") else "image/jpeg"
    description = "Cover"
    if len(data) + _flac_picture_header_size(source_mime, description) <= max_block_size:
        return data

    max_data_size = max_block_size - _flac_picture_header_size("image/jpeg", description)
    if max_data_size <= 0:
        raise ValueError("FLAC 图片块空间不足，无法写入封面。")

    try:
        with Image.open(BytesIO(data)) as source:
            source.load()
            image = ImageOps.exif_transpose(source)
            icc_profile = image.info.get("icc_profile")
            if "A" in image.getbands() or "transparency" in image.info:
                rgba = image.convert("RGBA")
                rgb = Image.new("RGB", rgba.size, "black")
                rgb.paste(rgba, (0, 0), rgba.getchannel("A"))
                image = rgb
            else:
                image = image.convert("RGB")
    except Exception as exc:
        raise ValueError("封面图片超过 FLAC 上限，且无法解码压缩。") from exc

    while True:
        best, minimum_quality_data = _best_flac_jpeg(image, max_data_size, icc_profile)
        if best is not None:
            return best
        if minimum_quality_data is None or image.size == (1, 1):
            raise ValueError("封面图片无法压缩到 FLAC 图片块上限以内。")

        scale = min(0.9, math.sqrt(max_data_size / len(minimum_quality_data)) * 0.95)
        width = max(1, int(image.width * scale))
        height = max(1, int(image.height * scale))
        if (width, height) == image.size:
            if image.width >= image.height:
                width = max(1, image.width - 1)
            else:
                height = max(1, image.height - 1)
        image = image.resize((width, height), Image.Resampling.LANCZOS)


def resize_cover_to_jpeg(data: bytes, size: tuple[int, int] | None) -> bytes:
    """Use the oriented source size when no resize target is supplied."""
    with Image.open(BytesIO(data)) as source:
        source.load()
        if (
            source.format == "JPEG"
            and source.mode == "RGB"
            and (size is None or source.size == size)
            and not source.info.get("progressive")
            and source.getexif().get(274, 1) == 1
        ):
            return data

        image = ImageOps.exif_transpose(source).convert("RGBA")
        if size is None:
            size = image.size
        width, height = size
        if image.size != size:
            if image.width * height >= image.height * width:
                fit_size = (width, max(1, round(image.height * width / image.width)))
            else:
                fit_size = (max(1, round(image.width * height / image.height)), height)
            if image.size != fit_size:
                image = image.resize(fit_size, Image.Resampling.LANCZOS)

        canvas = Image.new("RGB", size, "black")
        offset = ((width - image.width) // 2, (height - image.height) // 2)
        canvas.paste(image, offset, image.getchannel("A"))
        output = BytesIO()
        canvas.save(output, "JPEG", quality=90, progressive=False)
        return output.getvalue()
