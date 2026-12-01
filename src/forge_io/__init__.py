"""forge-io: read pixels via OIIO with optional OCIO transforms."""

from __future__ import annotations

from pathlib import Path

import numpy as np

from forge_io._color import apply_working_space
from forge_io._patterns import resolve_pattern
from forge_io._registry import get_reader
from forge_io._resize import fit_pixels, validate_max_size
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
    pixels = fit_pixels(np.ascontiguousarray(dec.pixels, dtype=np.float32), max_size)
    resolution = (int(pixels.shape[1]), int(pixels.shape[0]))
    metadata = dict(dec.metadata)
    if max_size is not None:
        metadata["resolution"] = resolution
    colorspace = dec.source_colorspace
    if working_space is not None:
        pixels, colorspace = apply_working_space(
            pixels,
            source_colorspace=dec.source_colorspace,
            working_space=working_space,
            assume_source=assume_source,
            ocio_config=ocio_config,
        )
    return Image(
        pixels=pixels,
        colorspace=colorspace,
        source_colorspace=dec.source_colorspace,
        bit_depth=dec.bit_depth,
        resolution=resolution,
        metadata=metadata,
        raw_header=dict(dec.raw_header),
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
    "UnsupportedFileError",
    "UNKNOWN_COLORSPACE",
    "read",
    "read_frame",
    "read_metadata",
    "resolve_pattern",
]
