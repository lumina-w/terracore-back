"""Profile photo processing.

A photo is never stored as it was uploaded. The bytes are decoded with Pillow, the
format comes from the decoded image (never the file name or the client content type),
and what is stored is a new WEBP drawn from the pixels alone: no EXIF, no ICC, no
trailing bytes. A polyglot (an image with a script or HTML appended) or a file that
only claims to be an image cannot survive that, and the stored name is a fresh uuid.
"""

import io
import uuid
import warnings

from django.core.files.base import ContentFile
from PIL import Image, ImageOps, UnidentifiedImageError
from rest_framework import serializers

AVATAR_MAX_BYTES = 2 * 1024 * 1024
AVATAR_MAX_SIDE = 8000
AVATAR_MAX_PIXELS = 25_000_000
AVATAR_SIZE = 512
ALLOWED_FORMATS = {"JPEG", "PNG", "WEBP"}

TYPE_MSG = "Sube una foto JPG, PNG o WEBP."
SIZE_MSG = "La foto pesa más de 2 MB."
DIMENSIONS_MSG = "La foto es demasiado grande. Usa una de máximo 8000 píxeles por lado."


def _invalid(msg):
    return serializers.ValidationError({"avatar": msg})


def process_avatar(upload) -> ContentFile:
    """Validates an uploaded photo and returns it re-encoded as a square-bounded WEBP."""
    if upload is None:
        raise _invalid(TYPE_MSG)
    if upload.size > AVATAR_MAX_BYTES:
        raise _invalid(SIZE_MSG)
    raw = upload.read(AVATAR_MAX_BYTES + 1)
    if len(raw) > AVATAR_MAX_BYTES:
        raise _invalid(SIZE_MSG)
    if not raw:
        raise _invalid(TYPE_MSG)

    with warnings.catch_warnings():
        # A decompression bomb warning becomes an error: such a file is refused.
        warnings.simplefilter("error", Image.DecompressionBombWarning)
        try:
            with Image.open(io.BytesIO(raw)) as probe:
                if probe.format not in ALLOWED_FORMATS:
                    raise _invalid(TYPE_MSG)
                width, height = probe.size
                if (
                    width > AVATAR_MAX_SIDE
                    or height > AVATAR_MAX_SIDE
                    or width * height > AVATAR_MAX_PIXELS
                ):
                    raise _invalid(DIMENSIONS_MSG)
                probe.verify()
            with Image.open(io.BytesIO(raw)) as img:
                img.load()
                img = ImageOps.exif_transpose(img)
                if img.mode in ("RGBA", "LA", "P"):
                    rgba = img.convert("RGBA")
                    flat = Image.new("RGB", rgba.size, (255, 255, 255))
                    flat.paste(rgba, mask=rgba.split()[-1])
                    img = flat
                else:
                    img = img.convert("RGB")
                img.thumbnail((AVATAR_SIZE, AVATAR_SIZE))
                # A new image from the pixels only: nothing of the original file is carried.
                clean = Image.new("RGB", img.size)
                clean.paste(img)
        except serializers.ValidationError:
            raise
        except (
            UnidentifiedImageError,
            Image.DecompressionBombError,
            Image.DecompressionBombWarning,
            OSError,
            SyntaxError,
            ValueError,
        ) as exc:
            if isinstance(exc, (Image.DecompressionBombError, Image.DecompressionBombWarning)):
                raise _invalid(DIMENSIONS_MSG) from exc
            raise _invalid(TYPE_MSG) from exc

    out = io.BytesIO()
    clean.save(out, format="WEBP", quality=85, method=4)
    return ContentFile(out.getvalue(), name=f"{uuid.uuid4().hex}.webp")


def avatar_url(user) -> str | None:
    """Relative url of a user's photo, the same shape in every response."""
    return user.avatar.url if user.avatar else None
