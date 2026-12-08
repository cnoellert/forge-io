"""Open-once sources for scrubbing and proxy builds (``forge_io.open``).

``read()`` is one decode per call — a fresh ffmpeg or ART-CMD process each
time. A :class:`Source` is opened once and serves frames by 0-based index:

* **Movies** (``.mov``/``.mp4``/…/editorial ``.mxf``): one PyAV decoder held
  open per source (``pip install "forge-io[av]"``). Stepping forward decodes
  only the next frame; a jump seeks to the nearest earlier keyframe and decodes
  forward from there. Without PyAV, each frame falls back to ``read()``'s
  ffmpeg path (correct, slow).
* **Image sequences** (a ``%04d`` or Flame ``[1001-1100]`` pattern, or any
  ``.ari``/``.arx`` frame of a clip): indexed over the frame files that exist
  on disk, in frame-number order.
* **Camera-raw clips** (ARRIRAW ``.mxf``, ``.r3d``): ``frame(i)`` is one
  vendor decode; :meth:`Source.frames` decodes a range in one ART-CMD/REDline
  call per 16-frame chunk — the background-proxy path.
* **Stills**: a one-frame source.

Pixels and colour follow exactly the same rules as ``read()``: the same
reader decode (PyAV's YUV→RGB matches the ffmpeg CLI path bit-for-bit up to
float rounding), the same ``max_size`` fit, the same ``working_space`` /
``assume_source`` handling, fixed when the source is opened.

A source is safe to share between threads (calls are serialised), but it is a
single decoder: a player wanting parallel decode opens one source per worker.
"""

from __future__ import annotations

import re
import threading
from collections.abc import Iterator
from dataclasses import replace
from fractions import Fraction
from pathlib import Path
from typing import Any

import numpy as np

from forge_io._assemble import assemble_image
from forge_io._registry import get_reader
from forge_io._resize import fit_size, validate_max_size
from forge_io._types import Image, ImageMetadata
from forge_io.exceptions import ImageDecodeError
from forge_io.readers._base import Reader, ReaderDecode

_PRINTF_RE = re.compile(r"%(0?)(\d*)d")
_FLAME_RE = re.compile(r"\[(\d+)\s*-\s*(\d+)\]")


def is_sequence_pattern(s: str) -> bool:
    """True for a printf (``%04d``) or Flame bracket (``[1001-1100]``) pattern."""
    return bool(_PRINTF_RE.search(s) or _FLAME_RE.search(s))


class Source:
    """An opened clip, sequence or still. Use :func:`forge_io.open` to create one.

    Attributes:
        path: the file or pattern that was opened.
        backend: which decoder serves frames (``"pyav"``, ``"ffmpeg"``,
            ``"art-cmd"``, ``"redline"``, ``"oiio"``, ``"sequence"``).
        metadata: header metadata for the whole clip; ``metadata.metadata
            ["frame_count"]`` equals :attr:`frame_count`.
        frame_count: number of frames served (indices ``0 .. frame_count - 1``).
    """

    backend: str = "?"

    def __init__(
        self,
        path: str | Path,
        metadata: ImageMetadata,
        frame_count: int,
        *,
        working_space: str | None,
        assume_source: str | None,
        ocio_config: str | Path | None,
    ) -> None:
        self.path = path
        self.frame_count = int(frame_count)
        canonical = dict(metadata.metadata)
        canonical["frame_count"] = self.frame_count
        self.metadata = replace(metadata, metadata=canonical)
        self._color = {
            "working_space": working_space,
            "assume_source": assume_source,
            "ocio_config": ocio_config,
        }
        self._lock = threading.RLock()
        self._closed = False

    # ----- public API ------------------------------------------------------

    def frame(self, i: int, *, max_size: int | None = None) -> Image:
        """Decode frame ``i`` (0-based) and return it as an :class:`Image`."""
        max_size = validate_max_size(max_size)
        i = self._check_index(i)
        with self._lock:
            self._check_open()
            dec = self._decode(i, max_size)
        return self._assemble(dec, max_size)

    def frames(
        self, start: int = 0, count: int | None = None, *, max_size: int | None = None
    ) -> Iterator[Image]:
        """Iterate frames ``start .. start + count - 1`` (default: to the end).

        Decoded lazily, in order, using each backend's batch path (one
        ART-CMD/REDline call per 16 frames for raw; sequential decode for
        movies). Arguments are validated immediately, not on first iteration.
        """
        max_size = validate_max_size(max_size)
        start = self._check_index(start)
        if count is None:
            count = self.frame_count - start
        if not isinstance(count, int) or count < 0:
            raise ValueError(f"count must be a non-negative int, got {count!r}")
        if start + count > self.frame_count:
            raise IndexError(
                f"frames {start}..{start + count - 1} exceed frame_count {self.frame_count}"
            )
        self._check_open()
        return self._iter_frames(start, count, max_size)

    def close(self) -> None:
        """Release the decoder. Further ``frame()`` calls raise ``ValueError``."""
        with self._lock:
            if not self._closed:
                self._closed = True
                self._close()

    @property
    def closed(self) -> bool:
        return self._closed

    def __enter__(self) -> Source:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def __len__(self) -> int:
        return self.frame_count

    def __repr__(self) -> str:
        state = "closed" if self._closed else "open"
        return (
            f"<{type(self).__name__} {self.backend} {self.path!s} "
            f"frames={self.frame_count} {state}>"
        )

    # ----- subclass hooks --------------------------------------------------

    def _decode(self, i: int, max_size: int | None) -> ReaderDecode:
        raise NotImplementedError

    def _decode_range(self, start: int, count: int, max_size: int | None) -> Iterator[ReaderDecode]:
        for i in range(start, start + count):
            yield self._decode(i, max_size)

    def _close(self) -> None:
        pass

    # ----- helpers ---------------------------------------------------------

    def _iter_frames(self, start: int, count: int, max_size: int | None) -> Iterator[Image]:
        decs = self._decode_range(start, count, max_size)
        while True:
            with self._lock:
                self._check_open()
                try:
                    dec = next(decs)
                except StopIteration:
                    return
            yield self._assemble(dec, max_size)

    def _assemble(self, dec: ReaderDecode, max_size: int | None) -> Image:
        return assemble_image(dec, max_size=max_size, **self._color)

    def _check_index(self, i: Any) -> int:
        if isinstance(i, bool) or not isinstance(i, (int, np.integer)):
            raise TypeError(f"frame index must be an int, got {i!r}")
        i = int(i)
        if not 0 <= i < self.frame_count:
            raise IndexError(f"frame {i} out of range for {self.frame_count} frame(s)")
        return i

    def _check_open(self) -> None:
        if self._closed:
            raise ValueError(f"source is closed: {self.path}")


# ---------- stills + reader-backed clips -----------------------------------


class _StillSource(Source):
    """A single image file: one frame."""

    backend = "oiio"

    def __init__(self, path: Path, reader: Reader, **color: Any) -> None:
        self._reader = reader
        super().__init__(path, reader.read_header_only(path), 1, **color)

    def _decode(self, i: int, max_size: int | None) -> ReaderDecode:
        return self._reader.read_pixels(Path(self.path), max_size=max_size)


class _ClipSource(Source):
    """A multi-frame file decoded through its reader (ART-CMD, REDline, ffmpeg CLI)."""

    def __init__(self, path: Path, reader: Reader, backend: str, **color: Any) -> None:
        self._reader = reader
        self.backend = backend
        meta = reader.read_header_only(path)
        count = meta.metadata.get("frame_count")
        if not count:
            raise ImageDecodeError(path, "clip reports no frame_count; cannot index frames")
        super().__init__(path, meta, int(count), **color)

    def _decode(self, i: int, max_size: int | None) -> ReaderDecode:
        return self._reader.read_pixels(Path(self.path), frame_index=i, max_size=max_size)

    def _decode_range(self, start: int, count: int, max_size: int | None) -> Iterator[ReaderDecode]:
        return iter(self._reader.read_range(Path(self.path), start, count, max_size=max_size))


# ---------- image sequences ------------------------------------------------


def scan_sequence(pattern: str) -> list[tuple[int, Path]]:
    """``(frame_number, path)`` for every existing file matching ``pattern``, sorted.

    printf patterns (``%04d`` exact width, ``%d`` any width) match any frame
    number; a Flame range ``[1001-1100]`` restricts to that range.
    """
    p = Path(pattern).expanduser()
    name = p.name
    m = _PRINTF_RE.search(name)
    lo = hi = None
    if m:
        width = int(m.group(2)) if m.group(2) else 0
        digits = rf"(\d{{{width}}})" if m.group(1) and width else r"(\d+)"
    else:
        m = _FLAME_RE.search(name)
        if m is None:
            raise ValueError(f"not a sequence pattern (need %04d or [a-b]): {pattern!r}")
        a, b = m.group(1), m.group(2)
        digits = rf"(\d{{{len(a)}}})"
        lo, hi = int(a), int(b)
    rx = re.compile("^" + re.escape(name[: m.start()]) + digits + re.escape(name[m.end() :]) + "$")
    if is_sequence_pattern(str(p.parent)):
        raise ValueError(f"frame token must be in the file name, not the directory: {pattern!r}")
    try:
        entries = list(p.parent.iterdir())
    except OSError as e:
        raise FileNotFoundError(f"cannot list sequence directory {p.parent}: {e}") from e
    out: list[tuple[int, Path]] = []
    for entry in entries:
        mm = rx.match(entry.name)
        if mm is None:
            continue
        n = int(mm.group(1))
        if lo is not None and not lo <= n <= hi:  # type: ignore[operator]
            continue
        out.append((n, entry.resolve()))
    out.sort()
    return out


class _SequenceSource(Source):
    """One file per frame; index ``i`` is the ``i``-th existing frame by number."""

    backend = "sequence"

    def __init__(self, pattern: str, **color: Any) -> None:
        frames = scan_sequence(pattern)
        if not frames:
            raise FileNotFoundError(f"no frames on disk match {pattern!r}")
        self.frame_numbers: tuple[int, ...] = tuple(n for n, _ in frames)
        self._paths: tuple[Path, ...] = tuple(p for _, p in frames)
        self._reader = get_reader(self._paths[0])
        super().__init__(
            pattern, self._reader.read_header_only(self._paths[0]), len(frames), **color
        )

    @property
    def first_frame(self) -> int:
        return self.frame_numbers[0]

    def frame_path(self, i: int) -> Path:
        return self._paths[self._check_index(i)]

    def _decode(self, i: int, max_size: int | None) -> ReaderDecode:
        return self._reader.read_pixels(self._paths[i], max_size=max_size)


# ---------- movies via PyAV ------------------------------------------------

# Jumps forward by up to this many seconds decode through instead of seeking:
# a seek decodes from the previous keyframe anyway.
_FORWARD_WINDOW_S = 2.0
# After a seek that lands past the target, retry this many seconds earlier.
_SEEK_BACKOFF_S = (1.0, 5.0, 30.0)


def pyav_available() -> bool:
    try:
        import av  # noqa: F401
    except ImportError:
        return False
    return True


class _PyAVSource(Source):
    """One persistent PyAV decoder; frame index ↔ pts at the stream's frame rate."""

    backend = "pyav"

    def __init__(self, path: Path, reader: Reader, **color: Any) -> None:
        import av

        meta = reader.read_header_only(path)  # ffprobe: same metadata as read()
        self._container = av.open(str(path))
        try:
            self._stream = self._container.streams.video[0]
            self._stream.thread_type = "AUTO"
            rate = self._stream.base_rate or self._stream.average_rate or self._stream.guessed_rate
            if not rate:
                raise ImageDecodeError(path, "video stream has no frame rate")
            self._fps = Fraction(rate)
            self._tb = Fraction(self._stream.time_base)
            start = self._stream.start_time
            self._start_pts = int(start) if start is not None else 0
            count = meta.metadata.get("frame_count") or self._stream.frames
            if not count:
                raise ImageDecodeError(path, "movie reports no frame count; cannot index frames")
        except Exception:
            self._container.close()
            raise
        self._bit_depth = meta.bit_depth
        self._iter: Iterator[Any] | None = None
        self._next_index: int | None = None
        self._last: tuple[int, Any] | None = None
        self.seeks = 0  # diagnostics: how many times the decoder had to seek
        super().__init__(path, meta, int(count), **color)

    # index <-> pts
    def _index_of(self, frame: Any) -> int:
        pts = frame.pts if frame.pts is not None else frame.dts
        return round((pts - self._start_pts) * self._tb * self._fps)

    def _pts_of(self, i: int) -> int:
        return self._start_pts + int(Fraction(i) / self._fps / self._tb)

    def _seek(self, i: int) -> None:
        self.seeks += 1
        self._container.seek(
            max(self._pts_of(max(i, 0)), self._start_pts),
            stream=self._stream,
            backward=True,
            any_frame=False,
        )
        self._iter = self._container.decode(self._stream)
        self._next_index = None

    def _advance_to(self, i: int, *, after_seek: bool) -> Any | None:
        """Decode forward to frame ``i``; ``None`` if a seek overshot it."""
        assert self._iter is not None
        first = after_seek
        for f in self._iter:
            idx = self._index_of(f)
            self._next_index = idx + 1
            self._last = (idx, f)
            if idx < i:
                first = False
                continue
            if idx > i and first:
                return None  # seek landed past the target: back off
            return f  # idx == i, or a gap in pts: nearest following (like read()'s gte)
        self._iter = None
        self._next_index = None
        raise IndexError(f"frame {i} is past the end of the decoded stream ({self.path})")

    def _video_frame(self, i: int) -> Any:
        if self._last is not None and self._last[0] == i:
            return self._last[1]
        window = int(self._fps * Fraction(_FORWARD_WINDOW_S))
        if (
            self._iter is not None
            and self._next_index is not None
            and self._next_index <= i <= self._next_index + window
        ):
            f = self._advance_to(i, after_seek=False)
            if f is not None:
                return f
        for back_s in (0.0, *_SEEK_BACKOFF_S):
            self._seek(i - int(self._fps * Fraction(back_s)))
            f = self._advance_to(i, after_seek=True)
            if f is not None:
                return f
        self._seek(0)
        f = self._advance_to(i, after_seek=False)
        assert f is not None
        return f

    def _decode(self, i: int, max_size: int | None) -> ReaderDecode:
        vf = self._video_frame(i)
        w, h = vf.width, vf.height
        tw, th = fit_size(w, h, max_size)
        if (tw, th) == (w, h):
            rgb = vf.reformat(format="rgb48le")
        else:
            rgb = vf.reformat(width=tw, height=th, format="rgb48le", interpolation="AREA")
        pixels = rgb.to_ndarray().astype(np.float32) * np.float32(1.0 / 65535.0)
        canonical = dict(self.metadata.metadata)
        canonical["resolution"] = (int(pixels.shape[1]), int(pixels.shape[0]))
        return ReaderDecode(
            pixels=pixels,
            source_colorspace=self.metadata.source_colorspace,
            bit_depth=self._bit_depth,
            resolution=canonical["resolution"],
            metadata=canonical,
            raw_header={"frame_index": i, "pts": vf.pts, "key_frame": bool(vf.key_frame)},
        )

    def _close(self) -> None:
        self._iter = None
        self._last = None
        self._container.close()


# ---------- factory --------------------------------------------------------


def open_source(
    path_or_pattern: str | Path,
    *,
    working_space: str | None = None,
    assume_source: str | None = None,
    ocio_config: str | Path | None = None,
) -> Source:
    """Implementation of :func:`forge_io.open`."""
    from forge_io.readers.arri_reader import ArriRawReader, _printf_pattern_for
    from forge_io.readers.ffmpeg_reader import FFmpegReader
    from forge_io.readers.red_reader import RedRawReader

    color: dict[str, Any] = {
        "working_space": working_space,
        "assume_source": assume_source,
        "ocio_config": ocio_config,
    }
    s = str(path_or_pattern)
    if is_sequence_pattern(Path(s).name):
        return _SequenceSource(s, **color)
    p = Path(s).expanduser().resolve()
    if not p.is_file():
        raise FileNotFoundError(str(p))
    reader = get_reader(p)
    suffix = p.suffix.lower()
    if isinstance(reader, ArriRawReader) and suffix in (".ari", ".arx"):
        return _SequenceSource(str(p.parent / _printf_pattern_for(p)), **color)
    if isinstance(reader, FFmpegReader):
        if pyav_available():
            return _PyAVSource(p, reader, **color)
        return _ClipSource(p, reader, "ffmpeg", **color)
    if isinstance(reader, ArriRawReader):
        return _ClipSource(p, reader, "art-cmd", **color)
    if isinstance(reader, RedRawReader):
        return _ClipSource(p, reader, "redline", **color)
    return _StillSource(p, reader, **color)


__all__ = ["Source", "is_sequence_pattern", "open_source", "pyav_available", "scan_sequence"]
