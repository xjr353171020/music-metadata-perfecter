"""Convert embedded artwork to baseline RGB JPEG, optionally fitting a target size."""

from io import BytesIO

from PIL import Image, ImageOps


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
