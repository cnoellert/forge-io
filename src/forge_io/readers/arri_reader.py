"""ARRIRAW (``.ari`` / ``.arx`` / MXF-wrapped) reader — two backends, same surface.

Handles both ARRIRAW packagings: ``.ari``/``.arx`` sequences (one file per frame)
and MXF-wrapped ARRIRAW (a single multi-frame ``.mxf``, e.g. ALEXA 35). The
``.mxf`` extension is shared with editorial containers and Sony X-OCN, so it is
claimed only when ffprobe essence classification identifies ARRIRAW (see
``ffmpeg_reader._classify_mxf``); MXF decode uses ``--start N --duration 1`` on
the single file (intra-clip ``frame_index``), while ``.ari``/``.arx`` compute a
sequence offset from the filename.

Backends (selected at call time, in order):

1. **ARRI Image SDK pybind11** — ``FORGE_ARRI_SDK_PATH`` points at the SDK
   shared library and the eventual ``forge-io-arri`` sibling package is
   importable. Fast in-process decode. Pending real implementation (the
   ``ctypes.CDLL`` gate here only confirms the library loads; the sibling
   does the actual binding work).

2. **ART-CMD subprocess** — the ``art-cmd`` binary from ARRI Reference
   Tools, discovered automatically (see below) or named by
   ``FORGE_ARRI_ART_PATH``. forge-io shells out for
   each ``read`` / ``read_metadata`` call. Decodes single-frame ``.ari``
   or HDE-compressed ``.arx`` from a sequence directory; metadata via
   ``art-cmd export``. Authoritative ARRI color science (same Image SDK
   under the hood). Trade-off: per-call process spawn + EXR roundtrip
   to disk.

If neither backend is available, ``ArriSdkUnavailableError`` names both
env vars so the user knows their options.

forge-io does **not** redistribute either the ARRI Image SDK or ART-CMD.
Both are user-installed.

SDK discovery (option 1)
------------------------
Set ``FORGE_ARRI_SDK_PATH`` to the absolute path of the SDK shared library
(e.g. ``libArriImageSdk.dylib`` / ``.so`` / ``.dll`` — exact filename from
your Partner Program install). The gate (``_arri_sdk_available``) does a
coarse ``ctypes.CDLL`` load only.

ART-CMD discovery (option 2)
----------------------------
``art-cmd`` is found, in order, via ``FORGE_ARRI_ART_PATH`` (authoritative
when set — a bad value is not silently replaced), ``PATH``, next to the running
interpreter, and on macOS the newest ``/Applications/art-cmd_*/bin/art-cmd``
bundle. The gate verifies the file exists and is executable. ART-CMD is a free
download from `ARRI Reference Tools`_.

On macOS, Safari-downloaded ART-CMD bundles are quarantined; if the binary
fails to load its dylibs with "code signature ... not valid", clear the
quarantine with::

    xattr -dr com.apple.quarantine /Applications/art-cmd_*

.. _ARRI Reference Tools: https://www.arri.com/en/learn-help/learn-help-camera-system/tools/arri-reference-tool

Sequence offsets
----------------
``art-cmd`` takes a sequence directory (or printf pattern) plus
``--start N --duration M`` where N is the **offset within the clip**,
not the absolute frame number. forge-io scans the directory once to
find the lowest frame number and computes the offset for the requested
frame.

Decode contract
---------------
``read_pixels`` always requests ART's ``AP0/D60/linear`` (ACES AP0 scene-linear)
output from ART-CMD (uncompressed 16-bit half-float EXR), and reports
``source_colorspace="ACES2065-1"`` (OCIO-canonical for the same space).
Downstream OCIO transforms
operate on a known, camera-independent space. CPU render platform
(``--render-platform cpu``) is forced for bit-stable VFX output.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from forge_io._discovery import find_binary
from forge_io._types import ImageMetadata, merge_canonical
from forge_io.exceptions import ArriSdkUnavailableError, ImageDecodeError
from forge_io.readers import ffmpeg_reader as _ffmpeg_reader
from forge_io.readers._base import Reader, ReaderDecode
from forge_io.readers.ffmpeg_reader import _MXF_ARRIRAW

# .ari/.arx are one-file-per-frame sequences on disk; MXF-wrapped ARRIRAW is a
# single multi-frame file (decoded by intra-clip frame_index, like RED .r3d).
_ARRI_RAW_EXTENSIONS = frozenset({".ari", ".arx"})
_ARRI_MXF_EXTENSION = ".mxf"

FORGE_ARRI_SDK_PATH_ENV = "FORGE_ARRI_SDK_PATH"
FORGE_ARRI_ART_PATH_ENV = "FORGE_ARRI_ART_PATH"

# ART-CMD invocation defaults. Scene-linear ACES AP0 is ART's own default and
# the standard VFX intermediate; CPU platform is forced for deterministic decode.
# ``_ART_TARGET_COLORSPACE`` is the string ART-CMD itself accepts on its
# ``--target-colorspace`` argument; do not change without verifying ART-CMD's
# argument grammar.
_ART_TARGET_COLORSPACE = "AP0/D60/linear"
_ART_VIDEO_CODEC = "exr_uncompressed/f16"
_ART_RENDER_PLATFORM = "cpu"

# Reported as ``source_colorspace`` on the public Image. The pixels ART decodes
# to "AP0/D60/linear" are bit-identical to OCIO's canonical ``ACES2065-1``
# (AP0 primaries, D60 white, linear transfer). We emit the OCIO-canonical name
# so downstream OCIO transforms (configs in the wild use ``ACES2065-1``, not
# ``AP0/D60/linear``) resolve without an ``assume_source`` override.
_ART_SOURCE_COLORSPACE = "ACES2065-1"

_FRAME_NUMBER_RE = re.compile(r"\.(\d+)\.(?:ari|arx)$", re.IGNORECASE)

def _no_backend_msg() -> str:
    """Actionable error text, including every location ART-CMD discovery checked."""
    return (
        "ARRIRAW (.ari / .arx / MXF-wrapped) requires either:\n"
        f"  (1) the ARRI Image SDK ({FORGE_ARRI_SDK_PATH_ENV} pointing at the shared\n"
        "      library + the forge-io-arri sibling package — decode pending), or\n"
        "  (2) ART-CMD from ARRI Reference Tools (subprocess-based decode): on PATH,\n"
        "      next to the Python interpreter, in /Applications/art-cmd_*/bin on macOS,\n"
        f"      or named by {FORGE_ARRI_ART_PATH_ENV}.\n"
        "Neither is available in this environment. art-cmd searched:\n"
        f"{find_binary('art-cmd', FORGE_ARRI_ART_PATH_ENV).describe()}"
    )


def _arri_sdk_available() -> bool:
    """Coarse gate: ``FORGE_ARRI_SDK_PATH`` points at a loadable shared library."""
    env_path = os.environ.get(FORGE_ARRI_SDK_PATH_ENV)
    if not env_path:
        return False
    lib_path = Path(env_path).expanduser()
    if not lib_path.is_file():
        return False
    try:
        import ctypes

        ctypes.CDLL(str(lib_path))
    except OSError:
        return False
    return True


def _arri_art_path() -> Path | None:
    """ART-CMD via ``FORGE_ARRI_ART_PATH`` → PATH → interpreter dirs → newest
    ``/Applications/art-cmd_*/bin/art-cmd`` (macOS). See ``forge_io._discovery``."""
    return find_binary("art-cmd", FORGE_ARRI_ART_PATH_ENV).path


def _arri_art_available() -> bool:
    return _arri_art_path() is not None


def _parse_frame_number(path: Path) -> int:
    """Extract the trailing numeric frame index from an .ari/.arx filename."""
    m = _FRAME_NUMBER_RE.search(path.name)
    if m is None:
        raise ImageDecodeError(path, "no trailing frame number in .ari/.arx filename")
    return int(m.group(1))


def _clip_min_frame(clip_dir: Path, stem_base: str, ext: str) -> int:
    """Lowest frame number among ``stem_base.NNNNNNN.ext`` siblings in ``clip_dir``."""
    pattern = re.compile(rf"^{re.escape(stem_base)}\.(\d+){re.escape(ext)}$", re.IGNORECASE)
    frames: list[int] = []
    try:
        for entry in clip_dir.iterdir():
            m = pattern.match(entry.name)
            if m is not None:
                frames.append(int(m.group(1)))
    except OSError as e:
        raise ImageDecodeError(clip_dir, f"cannot list clip directory: {e}") from e
    if not frames:
        raise ImageDecodeError(clip_dir, f"no {ext} frames matching {stem_base!r} in directory")
    return min(frames)


def _printf_pattern_for(path: Path, width: int = 7) -> str:
    """Build the ART-CMD printf input pattern (e.g. ``CLIP.%07d.arx``) for a clip frame."""
    m = _FRAME_NUMBER_RE.search(path.name)
    if m is None:
        raise ImageDecodeError(path, "no trailing frame number in .ari/.arx filename")
    digits = m.group(1)
    width = len(digits)  # honour actual filename padding
    stem_base = path.name[: m.start()]
    return f"{stem_base}.%0{width}d{path.suffix.lower()}"


def _run_art_cmd(art_cmd: Path, args: Iterable[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    """Run ART-CMD with stderr captured for error reporting."""
    try:
        return subprocess.run(
            [str(art_cmd), *args],
            cwd=str(cwd),
            check=True,
            capture_output=True,
            text=True,
        )
    except subprocess.CalledProcessError as e:
        tail = (e.stderr or e.stdout or "").strip().splitlines()[-5:]
        raise ImageDecodeError(
            cwd,
            f"art-cmd failed (exit {e.returncode}): {' | '.join(tail) or 'no stderr'}",
        ) from e
    except FileNotFoundError as e:
        raise ImageDecodeError(cwd, f"art-cmd binary not found at {art_cmd}") from e


def _read_decoded_exr(exr_path: Path) -> tuple[Any, int, tuple[int, int], dict[str, Any]]:
    """Decode the EXR ART-CMD wrote, returning (pixels, bits, (w,h), raw_header)."""
    import numpy as np
    import OpenImageIO as oiio

    buf = oiio.ImageBuf(str(exr_path), 0, 0)
    if buf.has_error:
        raise ImageDecodeError(exr_path, buf.geterror() or "ImageBuf error on art-cmd output")
    spec = buf.spec()
    if spec.nchannels < 3:
        raise ImageDecodeError(exr_path, f"art-cmd EXR has {spec.nchannels} channels, need 3")
    out = oiio.ImageBuf()
    ch0, ch1, ch2 = spec.channelnames[:3]
    if not oiio.ImageBufAlgo.channels(out, buf, (ch0, ch1, ch2), ("R", "G", "B")):
        raise ImageDecodeError(exr_path, oiio.geterror() or "channel select failed")
    pixels = out.get_pixels(oiio.FLOAT)
    arr = np.asarray(pixels, dtype=np.float32)
    if arr.ndim == 2:
        arr = arr[..., np.newaxis]
    h, w, _ = arr.shape
    raw: dict[str, Any] = {}
    try:
        for a in spec.extra_attribs:
            v = a.value
            raw[str(a.name)] = v() if callable(v) else v
    except Exception:  # noqa: BLE001
        pass
    return arr, 16, (w, h), raw


def _decode_via_art_cmd(art_cmd: Path, path: Path) -> ReaderDecode:
    """Decode one frame of an ``.ari`` / ``.arx`` clip via ART-CMD subprocess."""
    requested = _parse_frame_number(path)
    clip_dir = path.parent
    ext = path.suffix.lower()
    stem_base = path.name[: _FRAME_NUMBER_RE.search(path.name).start()]  # type: ignore[union-attr]
    clip_min = _clip_min_frame(clip_dir, stem_base, ext)
    offset = requested - clip_min
    if offset < 0:
        raise ImageDecodeError(path, f"requested frame {requested} precedes clip start {clip_min}")
    pattern = _printf_pattern_for(path)
    with tempfile.TemporaryDirectory(prefix="forge-io-arri-") as tmp:
        tmp_dir = Path(tmp)
        _run_art_cmd(
            art_cmd,
            [
                "process",
                "--input",
                str(clip_dir / pattern),
                "--start",
                str(offset),
                "--duration",
                "1",
                "--target-colorspace",
                _ART_TARGET_COLORSPACE,
                "--video-codec",
                _ART_VIDEO_CODEC,
                "--render-platform",
                _ART_RENDER_PLATFORM,
                "--output",
                str(tmp_dir / "%07d.exr"),
                "--logpath",
                "",
            ],
            cwd=tmp_dir,
        )
        exrs = sorted(tmp_dir.glob("*.exr"))
        if not exrs:
            raise ImageDecodeError(path, "art-cmd produced no EXR output")
        pixels, bits, res, raw = _read_decoded_exr(exrs[0])
    meta = merge_canonical(None, resolution=res)
    return ReaderDecode(
        pixels=pixels,
        source_colorspace=_ART_SOURCE_COLORSPACE,
        bit_depth=bits,
        resolution=res,
        metadata=meta,
        raw_header=raw,
    )


def _decode_via_art_cmd_mxf(art_cmd: Path, path: Path, frame_index: int = 0) -> ReaderDecode:
    """Decode one frame of MXF-wrapped ARRIRAW via ART-CMD (single-file clip).

    Unlike ``.ari``/``.arx`` (one file per frame, sequence offset computed from
    the filename), MXF is a single multi-frame file: ``frame_index`` is the
    0-based intra-clip frame, passed to ART-CMD as ``--start N --duration 1``
    directly on the file — the RED ``.r3d`` model, not the ARI sequence model.
    Same decode contract (AP0/D60 scene-linear EXR → ``ACES2065-1``).
    """
    if frame_index < 0:
        raise ValueError(f"frame_index must be >= 0, got {frame_index}")
    with tempfile.TemporaryDirectory(prefix="forge-io-arri-mxf-") as tmp:
        tmp_dir = Path(tmp)
        _run_art_cmd(
            art_cmd,
            [
                "process",
                "--input",
                str(path),
                "--start",
                str(frame_index),
                "--duration",
                "1",
                "--target-colorspace",
                _ART_TARGET_COLORSPACE,
                "--video-codec",
                _ART_VIDEO_CODEC,
                "--render-platform",
                _ART_RENDER_PLATFORM,
                "--output",
                str(tmp_dir / "%07d.exr"),
                "--logpath",
                "",
            ],
            cwd=tmp_dir,
        )
        exrs = sorted(tmp_dir.glob("*.exr"))
        if not exrs:
            raise ImageDecodeError(path, "art-cmd produced no EXR output")
        pixels, bits, res, raw = _read_decoded_exr(exrs[0])
    meta = merge_canonical(None, resolution=res)
    return ReaderDecode(
        pixels=pixels,
        source_colorspace=_ART_SOURCE_COLORSPACE,
        bit_depth=bits,
        resolution=res,
        metadata=meta,
        raw_header=raw,
    )


def _parse_fraction(s: Any) -> float | None:
    """Parse ART-CMD's fraction strings like ``"24/1"`` or ``"217/15625"``.

    Returns ``None`` for anything that doesn't look like ``int/int``.
    """
    if not isinstance(s, str):
        return None
    parts = s.split("/")
    if len(parts) != 2:
        return None
    try:
        num, den = int(parts[0]), int(parts[1])
    except ValueError:
        return None
    if den == 0:
        return None
    return num / den


def _index_named_sets(sets: list[Any]) -> dict[str, dict[str, Any]]:
    """Index ART-CMD ``{metadataSetName, metadataSetPayload}`` lists by set name."""
    out: dict[str, dict[str, Any]] = {}
    for entry in sets:
        if not isinstance(entry, dict):
            continue
        name = entry.get("metadataSetName")
        payload = entry.get("metadataSetPayload")
        if isinstance(name, str) and isinstance(payload, dict):
            out[name] = payload
    return out


def _canonical_from_metadata_json(doc: dict[str, Any]) -> dict[str, Any]:
    """Extract canonical metadata from ART-CMD's structured export.

    ART-CMD groups clip metadata into named sets under
    ``clipBasedMetadataSets`` (e.g. ``Image Size``, ``Project Rate``) and
    ``descriptiveMetadataSets`` (e.g. ``Lens Device``). Each entry has
    ``{metadataSetName, metadataSetPayload, metadataSetSchemaUri}``. We
    index those and pull resolution / framerate / pixel aspect explicitly.

    Timecode is not reliably stored in single-frame ``.ari``/``.arx``
    clips — it typically comes from sidecar audio MXF. We leave it
    ``None`` rather than guess. Callers wanting timecode can dig into
    ``raw_header["art_cmd_export"]`` directly.
    """
    clip = _index_named_sets(doc.get("clipBasedMetadataSets") or [])
    desc = _index_named_sets(doc.get("descriptiveMetadataSets") or [])

    resolution: tuple[int, int] | None = None
    stored = (clip.get("Image Size") or {}).get("storedSize")
    if isinstance(stored, dict):
        w, h = stored.get("width"), stored.get("height")
        if isinstance(w, int) and isinstance(h, int):
            resolution = (w, h)

    framerate = _parse_fraction((clip.get("Project Rate") or {}).get("timebase"))

    # Pixel aspect of the *stored* image is always 1.0 for ARRIRAW (square
    # photosites). The lens squeeze factor is metadata for downstream desqueeze
    # and is preserved verbatim in raw_header — not promoted to pixel_aspect.
    pixel_aspect: float | None = 1.0 if resolution is not None else None

    return merge_canonical(
        None,
        resolution=resolution,
        framerate=framerate,
        timecode=None,
        pixel_aspect=pixel_aspect,
    )


def _metadata_via_art_cmd(art_cmd: Path, path: Path) -> ImageMetadata:
    """Export ART-CMD metadata for a single frame without decoding pixels."""
    pattern = _printf_pattern_for(path)
    clip_dir = path.parent
    with tempfile.TemporaryDirectory(prefix="forge-io-arri-meta-") as tmp:
        tmp_dir = Path(tmp)
        meta_path = tmp_dir / "metadata.json"
        _run_art_cmd(
            art_cmd,
            [
                "export",
                "--input",
                str(clip_dir / pattern),
                "--skip-audio",
                "--skip-look",
                "--output",
                str(meta_path),
                "--logpath",
                "",
            ],
            cwd=tmp_dir,
        )
        if not meta_path.is_file():
            raise ImageDecodeError(path, "art-cmd produced no metadata.json")
        try:
            doc = json.loads(meta_path.read_text())
        except json.JSONDecodeError as e:
            raise ImageDecodeError(path, f"malformed metadata.json: {e}") from e
    canonical = _canonical_from_metadata_json(doc)
    resolution = canonical.get("resolution")
    return ImageMetadata(
        colorspace=_ART_SOURCE_COLORSPACE,
        source_colorspace=_ART_SOURCE_COLORSPACE,
        bit_depth=16,
        resolution=resolution,
        metadata=canonical,
        raw_header={"art_cmd_export": doc},
    )


def _metadata_via_art_cmd_mxf(art_cmd: Path, path: Path) -> ImageMetadata:
    """Export ART-CMD metadata for an MXF-wrapped ARRIRAW clip (single file).

    Same ``export --skip-audio --skip-look`` invocation and JSON schema as the
    ``.ari``/``.arx`` path, but ``--input`` is the file directly (no sequence
    printf pattern).
    """
    with tempfile.TemporaryDirectory(prefix="forge-io-arri-mxf-meta-") as tmp:
        tmp_dir = Path(tmp)
        meta_path = tmp_dir / "metadata.json"
        _run_art_cmd(
            art_cmd,
            [
                "export",
                "--input",
                str(path),
                "--skip-audio",
                "--skip-look",
                "--output",
                str(meta_path),
                "--logpath",
                "",
            ],
            cwd=tmp_dir,
        )
        if not meta_path.is_file():
            raise ImageDecodeError(path, "art-cmd produced no metadata.json")
        try:
            doc = json.loads(meta_path.read_text())
        except json.JSONDecodeError as e:
            raise ImageDecodeError(path, f"malformed metadata.json: {e}") from e
    canonical = _canonical_from_metadata_json(doc)
    resolution = canonical.get("resolution")
    return ImageMetadata(
        colorspace=_ART_SOURCE_COLORSPACE,
        source_colorspace=_ART_SOURCE_COLORSPACE,
        bit_depth=16,
        resolution=resolution,
        metadata=canonical,
        raw_header={"art_cmd_export": doc},
    )


class ArriRawReader(Reader):
    """ARRIRAW reader — ``.ari``/``.arx`` sequences and MXF-wrapped ARRIRAW.

    ``.ari``/``.arx`` are one-file-per-frame sequences; ``.mxf`` is claimed only
    when essence classification identifies ARRIRAW (ALEXA 35 etc.), decoded as a
    single multi-frame clip via intra-clip ``frame_index``.
    """

    priority = 5  # before FFmpegReader (8) and OIIOReader (10)

    def _is_mxf(self, path: Path) -> bool:
        return path.suffix.lower() == _ARRI_MXF_EXTENSION

    def can_read(self, path: Path) -> bool:
        suffix = path.suffix.lower()
        if suffix in _ARRI_RAW_EXTENSIONS:
            return True
        if suffix == _ARRI_MXF_EXTENSION:
            return _ffmpeg_reader._classify_mxf(path) == _MXF_ARRIRAW
        return False

    def read_header_only(self, path: Path) -> ImageMetadata:
        p = path.expanduser().resolve()
        if not p.is_file():
            raise FileNotFoundError(str(p))
        if _arri_sdk_available():
            raise NotImplementedError(
                "ARRI SDK gate open but pybind11 sibling package is not yet implemented"
            )
        art = _arri_art_path()
        if art is not None:
            if self._is_mxf(p):
                return _metadata_via_art_cmd_mxf(art, p)
            return _metadata_via_art_cmd(art, p)
        raise ArriSdkUnavailableError(_no_backend_msg())

    def read_pixels(self, path: Path, **opts: Any) -> ReaderDecode:
        p = path.expanduser().resolve()
        if not p.is_file():
            raise FileNotFoundError(str(p))
        if _arri_sdk_available():
            raise NotImplementedError(
                "ARRI SDK gate open but pybind11 sibling package is not yet implemented"
            )
        art = _arri_art_path()
        if art is not None:
            if self._is_mxf(p):
                return _decode_via_art_cmd_mxf(art, p, frame_index=int(opts.get("frame_index", 0)))
            return _decode_via_art_cmd(art, p)
        raise ArriSdkUnavailableError(_no_backend_msg())


# Convenience: surface the art-cmd discovery helper for tests / tooling.
__all__ = [
    "ArriRawReader",
    "FORGE_ARRI_ART_PATH_ENV",
    "FORGE_ARRI_SDK_PATH_ENV",
    "_arri_art_available",
    "_arri_art_path",
    "_arri_sdk_available",
]
