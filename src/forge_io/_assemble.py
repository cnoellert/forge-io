"""Turn a ``ReaderDecode`` into the public ``Image`` (shared by ``read`` and ``Source``)."""

from __future__ import annotations

from pathlib import Path

import numpy as np

from forge_io._color import apply_working_space
from forge_io._resize import fit_pixels
from forge_io._types import Image
from forge_io.readers._base import ReaderDecode


def assemble_image(
    dec: ReaderDecode,
    *,
    max_size: int | None,
    working_space: str | None,
    assume_source: str | None,
    ocio_config: str | Path | None,
) -> Image:
    """Box-fit to ``max_size``, then apply ``working_space`` — the same steps for every path."""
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


__all__ = ["assemble_image"]
