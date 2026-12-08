"""forge-io: read pixels via OIIO with optional OCIO transforms."""

from __future__ import annotations

from pathlib import Path

from forge_io._assemble import assemble_image
from forge_io._patterns import resolve_pattern
from forge_io._registry import get_reader
from forge_io._resize import validate_max_size
from forge_io._source import Source, open_source
from forge_io._types import UNKNOWN_COLORSPACE, Image, ImageMetadata
from forge_io.exceptions import (
    AmbiguousExrError,
    ArriSdkUnavailableError,
    FFmpegUnavailableError,
    ForgeIOError,
    ImageDecodeError,
    OCIOConfigError,
    OCIOTransformError,
    RedSdkUnavailableError,
    SonyUnsupportedError,
    UnknownColorspaceTransformError,
    UnsupportedFileError,
)


def read(
    path: str | Path,
    *,
    working_space: str | None = None,
    assume_source: str | None = None,
    ocio_config: str | Path | None = None,
    frame_index: int = 0,
    max_size: int | None = None,
) -> Image:
    """Read an image file and return float32 RGB (H, W, 3).

    ``frame_index`` is the 0-based intra-clip frame for single-file raw
    clips (e.g. RED ``.r3d``). Readers that don't support intra-clip frame
    selection (OIIO, ARRI single-frame) ignore it. For image sequences,
    use :func:`read_frame` (which resolves a pattern + index to a path)
    instead.

    ``max_size`` (v0.9.0+) caps the longest edge of the returned image,
    keeping the aspect ratio and never upscaling. Each backend reduces as
    cheaply as it can (OIIO MIP level, ffmpeg ``scale``, ART-CMD
    ``--output-width``); any remainder is a box-filter downscale. With
    ``max_size``, ``Image.resolution`` and ``metadata["resolution"]`` describe
    the returned pixels — use :func:`read_metadata` for the source size.
    Colour handling is unchanged (the resize happens before ``working_space``).
    """
    max_size = validate_max_size(max_size)
    p = Path(path).expanduser().resolve()
    reader = get_reader(p)
    dec = reader.read_pixels(p, frame_index=frame_index, max_size=max_size)
    return assemble_image(
        dec,
        max_size=max_size,
        working_space=working_space,
        assume_source=assume_source,
        ocio_config=ocio_config,
    )


def read_frame(
    pattern: str,
    frame_idx: int,
    *,
    working_space: str | None = None,
    assume_source: str | None = None,
    ocio_config: str | Path | None = None,
    max_size: int | None = None,
) -> Image:
    """Resolve ``pattern`` with ``frame_idx`` and ``read`` the result."""
    return read(
        resolve_pattern(pattern, frame_idx),
        working_space=working_space,
        assume_source=assume_source,
        ocio_config=ocio_config,
        max_size=max_size,
    )


def open(  # noqa: A001 - deliberate, like gzip.open / av.open
    path_or_pattern: str | Path,
    *,
    working_space: str | None = None,
    assume_source: str | None = None,
    ocio_config: str | Path | None = None,
) -> Source:
    """Open a movie, camera-raw clip, image sequence or still once; read frames by index.

    Returns a :class:`Source` (also a context manager)::

        with forge_io.open("ref.mov") as src:
            src.frame_count, src.metadata
            img = src.frame(120, max_size=1152)
            for img in src.frames(0, 48, max_size=1152):
                ...

    ``path_or_pattern`` is a file, or a sequence pattern (``plate.%04d.exr`` /
    ``plate.[1001-1100].exr``); an ``.ari``/``.arx`` frame opens its whole clip.
    Movies keep one PyAV decoder alive (``forge-io[av]``; falls back to per-frame
    ffmpeg without it); raw clips batch :meth:`Source.frames` into one
    ART-CMD/REDline call per 16 frames. Frames carry the same pixels, colour and
    ``max_size`` behaviour as :func:`read`; ``working_space`` / ``assume_source``
    / ``ocio_config`` apply to every frame.
    """
    return open_source(
        path_or_pattern,
        working_space=working_space,
        assume_source=assume_source,
        ocio_config=ocio_config,
    )


def read_metadata(path: str | Path) -> ImageMetadata:
    """Read header metadata without decoding pixels (OIIO uses ``ImageInput`` + ``spec`` only)."""
    p = Path(path).expanduser().resolve()
    return get_reader(p).read_header_only(p)


__all__ = [
    "AmbiguousExrError",
    "ArriSdkUnavailableError",
    "FFmpegUnavailableError",
    "ForgeIOError",
    "Image",
    "ImageDecodeError",
    "ImageMetadata",
    "OCIOConfigError",
    "OCIOTransformError",
    "RedSdkUnavailableError",
    "SonyUnsupportedError",
    "UnknownColorspaceTransformError",
    "Source",
    "UnsupportedFileError",
    "UNKNOWN_COLORSPACE",
    # ``open`` is public (``forge_io.open``) but kept out of ``__all__`` so a
    # star import can't shadow the builtin ``open`` in the importing module.
    "read",
    "read_frame",
    "read_metadata",
    "resolve_pattern",
]
