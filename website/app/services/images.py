"""Uploads are decoded, stripped of metadata and re-encoded; original bytes are never kept."""
import io
import os
import re
import secrets
import shutil
import warnings
from pathlib import Path

from PIL import Image, ImageOps

MAX_FILES = 3
MAX_BYTES = 5 * 1024 * 1024
MAX_PIXELS = 50_000_000
MAX_SIDE = 2000
# Pillow format -> (extension, mime type)
FORMATS = {"JPEG": ("jpg", "image/jpeg"), "PNG": ("png", "image/png"),
           "WEBP": ("webp", "image/webp")}


class ImageError(Exception):
    def __init__(self, key: str):
        super().__init__(key)
        self.key = key


def process(files) -> list[dict]:
    """Validate every upload in memory. Nothing is written unless all of them pass."""
    files = [f for f in files if f and f.filename]
    if len(files) > MAX_FILES:
        raise ImageError("error.image_count")
    return [_process_one(f) for f in files]


def _process_one(upload) -> dict:
    data = upload.stream.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ImageError("error.image_size")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            image = Image.open(io.BytesIO(data), formats=list(FORMATS))
            kind = image.format
            if image.width * image.height > MAX_PIXELS:
                raise ImageError("error.image_size")
            image = ImageOps.exif_transpose(image)  # Keep orientation before dropping EXIF.
            image = image.convert("RGB" if kind == "JPEG" else "RGBA")
        image.thumbnail((MAX_SIDE, MAX_SIDE))
        clean = Image.new(image.mode, image.size)  # A fresh image carries no metadata.
        clean.paste(image)
        out = io.BytesIO()
        clean.save(out, format=kind)
    except ImageError:
        raise
    except Exception:
        raise ImageError("error.image_type") from None
    extension, mime = FORMATS[kind]
    name = re.sub(r"[^\w. -]", "_", os.path.basename(upload.filename.replace("\\", "/")))[-100:]
    return {"data": out.getvalue(), "random_filename": f"{secrets.token_hex(16)}.{extension}",
            "original_filename": name or "image", "mime_type": mime}


def store(processed: list[dict], folder: Path, max_total: int, min_free: int) -> list[Path]:
    if not processed:
        return []
    needed = sum(len(item["data"]) for item in processed)
    used = sum(p.stat().st_size for p in folder.iterdir() if p.is_file())
    if used + needed > max_total or shutil.disk_usage(folder).free - needed < min_free:
        raise ImageError("error.storage_full")
    written = []
    try:
        for item in processed:
            path = folder / item["random_filename"]
            descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL
                                 | getattr(os, "O_BINARY", 0), 0o600)  # Windows: no newline translation.
            written.append(path)
            with os.fdopen(descriptor, "wb") as handle:
                handle.write(item["data"])
    except OSError:
        remove(written)
        raise ImageError("error.storage_full") from None
    return written


def remove(paths) -> None:
    for path in paths:
        Path(path).unlink(missing_ok=True)
