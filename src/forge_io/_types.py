"""Stable public types and canonical metadata keys."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

import numpy as np

# Public contract: only this string means unknown colorspace for API outputs.
UNKNOWN_COLORSPACE = "unknown"

# Canonical metadata keys (semver-stable). Every key is always present; value may be None.
CANONICAL_METADATA_KEYS: tuple[str, ...] = (
    "resolution",
    "pixel_aspect",
    "timecode",
    "framerate",
    "frame_count",  # v0.8.0+: frames in the clip/container (None for a single still file)
)

# raw_header["clip_identity"] keys (v0.8.0+) for camera-original readers: how a
# delivery is matched back to its camera clip. raw_header is not semver-stable,
# but these four keys are always present when the dict is (value may be None).
CLIP_IDENTITY_KEYS: tuple[str, ...] = (
    "clip_name",
    "reel_name",
    "camera_index",
    "camera_serial",
)


def clip_identity(**values: Any) -> dict[str, Any]:
    """Build a ``raw_header["clip_identity"]`` dict; empty strings become ``None``."""
    out: dict[str, Any] = {k: None for k in CLIP_IDENTITY_KEYS}
    for k, v in values.items():
        if k not in out:
            raise KeyError(k)
        out[k] = v if v not in ("", None) else None
    return out


def empty_canonical_metadata() -> dict[str, Any]:
    return {k: None for k in CANONICAL_METADATA_KEYS}


def merge_canonical(
    base: Mapping[str, Any] | None,
    *,
    resolution: tuple[int, int] | None = None,
    pixel_aspect: float | None = None,
    timecode: str | None = None,
    framerate: float | None = None,
    frame_count: int | None = None,
) -> dict[str, Any]:
    out = dict(empty_canonical_metadata())
    if base:
        for k in CANONICAL_METADATA_KEYS:
            if k in base:
                out[k] = base[k]
    if resolution is not None:
        out["resolution"] = resolution
    if pixel_aspect is not None:
        out["pixel_aspect"] = pixel_aspect
    if timecode is not None:
        out["timecode"] = timecode
    if framerate is not None:
        out["framerate"] = framerate
    if frame_count is not None:
        out["frame_count"] = frame_count
    return out


@dataclass(frozen=True, slots=True)
class Image:
    """Decoded image: float32 RGB (H, W, 3), channels-last."""

    pixels: np.ndarray
    colorspace: str
    source_colorspace: str
    bit_depth: int
    resolution: tuple[int, int]
    metadata: dict[str, Any] = field(default_factory=empty_canonical_metadata)
    raw_header: dict[str, Any] = field(default_factory=dict)  # noqa: RUF012 - mutable default via factory


@dataclass(frozen=True, slots=True)
class ImageMetadata:
    """Header-level information without full pixel decode."""

    colorspace: str
    source_colorspace: str
    bit_depth: int
    resolution: tuple[int, int] | None
    metadata: dict[str, Any] = field(default_factory=empty_canonical_metadata)
    raw_header: dict[str, Any] = field(default_factory=dict)  # noqa: RUF012 - mutable default via factory
