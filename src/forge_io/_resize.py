"""Reduced-resolution reads (``max_size``): target size + the generic fit step.

Readers reduce as cheaply as their backend allows (OIIO MIP level, ffmpeg
``scale``, ART-CMD ``--output-width``); :func:`fit_pixels` is the shared final
step that guarantees the contract for every reader:

* the longest edge is at most ``max_size``; aspect ratio is kept (the short
  edge is rounded to the nearest pixel, minimum 1);
* images already within ``max_size`` are returned untouched — never upscaled.

Downscaling uses an area-averaging **box** filter: no negative lobes, so no
ringing or negative pixels around highlights in scene-linear data, and fast
(~10 ms for 4608×3164 → 1152×791 float RGB).
"""

from __future__ import annotations

from typing import Any

import numpy as np

RESIZE_FILTER = "box"


def validate_max_size(max_size: Any) -> int | None:
    """``None`` or a positive ``int``; anything else is a ``ValueError``/``TypeError``."""
    if max_size is None:
        return None
    if isinstance(max_size, bool) or not isinstance(max_size, (int, np.integer)):
        raise TypeError(f"max_size must be a positive int or None, got {max_size!r}")
    if max_size < 1:
        raise ValueError(f"max_size must be >= 1, got {max_size}")
    return int(max_size)


def fit_size(width: int, height: int, max_size: int | None) -> tuple[int, int]:
    """``(w, h)`` scaled so the longest edge is ``<= max_size``; unchanged if it already fits."""
    if max_size is None or max(width, height) <= max_size:
        return width, height
    if width >= height:
        return max_size, max(1, round(height * max_size / width))
    return max(1, round(width * max_size / height)), max_size


def resize_buf(buf: Any, size: tuple[int, int]) -> Any:
    """Box-filter resize of an OIIO ``ImageBuf`` to ``size`` (w, h), all channels."""
    import OpenImageIO as oiio

    w, h = size
    nch = buf.spec().nchannels
    out = oiio.ImageBufAlgo.resize(
        buf, filtername=RESIZE_FILTER, roi=oiio.ROI(0, w, 0, h, 0, 1, 0, nch)
    )
    if out.has_error:
        raise RuntimeError(out.geterror() or "ImageBufAlgo.resize failed")
    return out


def fit_pixels(pixels: np.ndarray, max_size: int | None) -> np.ndarray:
    """Downscale an ``(H, W, C)`` float array to fit ``max_size`` (no-op when it fits)."""
    h, w = pixels.shape[:2]
    target = fit_size(w, h, max_size)
    if target == (w, h):
        return pixels
    import OpenImageIO as oiio

    out = resize_buf(oiio.ImageBuf(np.ascontiguousarray(pixels, dtype=np.float32)), target)
    arr = np.asarray(out.get_pixels(oiio.FLOAT), dtype=np.float32)
    if arr.ndim == 2:
        arr = arr[..., np.newaxis]
    return arr


__all__ = ["RESIZE_FILTER", "fit_pixels", "fit_size", "resize_buf", "validate_max_size"]
