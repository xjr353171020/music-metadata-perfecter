"""Convert embedded artwork to an exact-size, baseline RGB JPEG."""

from io import BytesIO

from PIL import Image, ImageOps


def resize_cover_to_jpeg(data: bytes, size: tuple[int, int]) -> bytes:
    """Fit the whole image inside the target, with a centered black matte."""
    width, height = size
    with Image.open(BytesIO(data)) as source:
        source.load()
        if (
            source.format == "JPEG"
            and source.mode == "RGB"
            and source.size == size
            and not source.info.get("progressive")
            and source.getexif().get(274, 1) == 1
        ):
            return data

        image = ImageOps.exif_transpose(source).convert("RGBA")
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
