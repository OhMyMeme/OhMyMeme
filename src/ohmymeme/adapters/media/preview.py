from pathlib import Path

from PIL import Image, ImageOps


# 只输出重新编码的像素，去除源图附带的元数据。
def render_preview(
    source: Path,
    destination: Path,
    *,
    max_edge: int = 768,
    fmt: str = "jpeg",
    animated_grid: bool = True,
) -> dict:
    with Image.open(source) as image:
        count = max(1, getattr(image, "n_frames", 1))
        grid = count > 1 and animated_grid
        if grid:
            indices = (
                range(count)
                if count < 4
                else (0, count // 3, 2 * count // 3, count - 1)
            )
            cell = max(32, max_edge // 2)
            output = Image.new("RGBA", (2 * cell, cell if count == 2 else 2 * cell))
            for position, index in enumerate(indices):
                image.seek(index)
                frame = image.convert("RGBA")
                frame.thumbnail((cell, cell), Image.Resampling.LANCZOS)
                output.paste(
                    frame,
                    (
                        position % 2 * cell + (cell - frame.width) // 2,
                        position // 2 * cell + (cell - frame.height) // 2,
                    ),
                )
        else:
            image.seek(0)
            output = (ImageOps.exif_transpose(image) if count == 1 else image).convert(
                "RGBA"
            )
            output.thumbnail((max_edge, max_edge), Image.Resampling.LANCZOS)
    output.info.clear()
    if fmt == "jpeg":
        background = Image.new("RGB", output.size, "white")
        background.paste(output, mask=output.getchannel("A"))
        background.save(destination, "JPEG", quality=85, optimize=True)
    elif fmt == "png":
        output.save(destination, "PNG")
    elif fmt == "webp":
        output.save(destination, "WEBP", quality=85)
    else:
        raise ValueError("invalid_service_arguments")
    return {
        "mime_type": f"image/{fmt}",
        "width": output.width,
        "height": output.height,
        "frame_count": count,
        "grid": grid,
    }
