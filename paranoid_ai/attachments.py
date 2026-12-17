"""Image bytes come from the original upload, never a path in model output."""

import base64
import re

from .catalog import name

MAX_BYTES = 20 * 1024**2


def mime(data):
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return "image/webp"
    raise ValueError("Use PNG, JPEG, WebP or GIF")


def folder(root, project):
    parent = root / "attachments"
    dest = parent / name(project)
    if parent.is_symlink() or dest.is_symlink():
        raise ValueError("Attachment folders cannot be links")
    return dest


def images(root, data):
    files = data.get("attachments", [])
    if not isinstance(files, list) or len(files) > 4:
        raise ValueError("Attach up to four images per request")
    remaining = MAX_BYTES
    parts = []
    for file in files:
        if (
            not data["access"]
            or not re.fullmatch(r"attachment-[a-f0-9]{12}\.[a-z0-9]+", name(file))
            or "/project/" + file not in data["prompt"]
        ):
            raise ValueError("Attach an image with project access enabled.")
        path = folder(root, data["project"]) / file
        if path.is_symlink() or not path.is_file():
            raise ValueError("Image unavailable in this project. Attach it again.")
        with path.open("rb") as stream:
            raw = stream.read(remaining + 1)
        remaining -= len(raw)
        if remaining < 0:
            raise ValueError("Combined image size exceeds 20 MiB")
        url = f"data:{mime(raw)};base64," + base64.b64encode(raw).decode("ascii")
        parts.append(dict(type="image_url", image_url=dict(url=url)))
    return parts
