"""Open-once sources (issue #5): ``forge_io.open`` → frame(i) / frames(start, count)."""

from __future__ import annotations

import random
import subprocess
from pathlib import Path
from typing import Any

import numpy as np
import pytest

import forge_io
from forge_io import _source, read
from forge_io._source import is_sequence_pattern, scan_sequence
from forge_io._types import ImageMetadata, merge_canonical
from forge_io.readers import arri_reader, ffmpeg_reader, red_reader
from forge_io.readers._base import Reader, ReaderDecode

oiio = pytest.importorskip("OpenImageIO", exc_type=ImportError)

OCIO_CONFIG = Path(__file__).resolve().parent / "fixtures" / "ocio" / "minimal.ocio"


def _write_exr(path: Path, value: float, w: int = 32, h: int = 20) -> None:
    arr = np.full((h, w, 3), value, dtype=np.float32)
    arr[0, 0] = (1.0, 0.0, 0.0)
    assert oiio.ImageBuf(arr).write(str(path))


def _make_sequence(tmp_path: Path, numbers: list[int], name: str = "plate") -> Path:
    d = tmp_path / "seq"
    d.mkdir(exist_ok=True)
    for n in numbers:
        _write_exr(d / f"{name}.{n:04d}.exr", value=n / 10000.0)
    return d


# ---------- pattern helpers ----------------------------------------------


@pytest.mark.parametrize(
    ("s", "expected"),
    [
        ("plate.%04d.exr", True),
        ("plate.%d.exr", True),
        ("plate.[1001-1100].exr", True),
        ("plate.1001.exr", False),
        ("ref.mov", False),
        ("100%.exr", False),
    ],
)
def test_is_sequence_pattern(s: str, expected: bool) -> None:
    assert is_sequence_pattern(s) is expected


def test_scan_sequence_printf_exact_width(tmp_path: Path) -> None:
    d = _make_sequence(tmp_path, [1003, 1001, 1002])
    (d / "plate.12345.exr").write_bytes(b"")  # wrong width: not part of %04d
    (d / "other.1001.exr").write_bytes(b"")
    found = scan_sequence(str(d / "plate.%04d.exr"))
    assert [n for n, _ in found] == [1001, 1002, 1003]
    found_any = scan_sequence(str(d / "plate.%d.exr"))
    assert [n for n, _ in found_any] == [1001, 1002, 1003, 12345]


def test_scan_sequence_flame_range(tmp_path: Path) -> None:
    d = _make_sequence(tmp_path, [999, 1001, 1002, 1005])
    found = scan_sequence(str(d / "plate.[1001-1004].exr"))
    assert [n for n, _ in found] == [1001, 1002]


def test_scan_sequence_rejects_token_in_directory(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        scan_sequence(str(tmp_path / "shot_%02d" / "plate.%04d.exr"))


# ---------- sequences ------------------------------------------------------


def test_sequence_source_indexes_existing_frames(tmp_path: Path) -> None:
    d = _make_sequence(tmp_path, [1001, 1002, 1004])  # 1003 missing
    with forge_io.open(str(d / "plate.%04d.exr")) as src:
        assert src.backend == "sequence"
        assert src.frame_count == len(src) == 3
        assert src.frame_numbers == (1001, 1002, 1004)
        assert src.first_frame == 1001
        assert src.metadata.metadata["frame_count"] == 3
        assert src.frame_path(2).name == "plate.1004.exr"
        img = src.frame(2)
        np.testing.assert_array_equal(img.pixels, read(d / "plate.1004.exr").pixels)
        values = [float(im.pixels[5, 5, 1]) for im in src.frames()]
        assert values == pytest.approx([0.1001, 0.1002, 0.1004], abs=1e-6)


def test_sequence_source_max_size_and_working_space(tmp_path: Path) -> None:
    pytest.importorskip("PyOpenColorIO", exc_type=ImportError)
    d = _make_sequence(tmp_path, [1, 2])
    kw: dict[str, Any] = {
        "working_space": "sRGB - Display",
        "assume_source": "linear",
        "ocio_config": OCIO_CONFIG,
    }
    with forge_io.open(str(d / "plate.%04d.exr"), **kw) as src:
        img = src.frame(1, max_size=16)
    ref = read(d / "plate.0002.exr", max_size=16, **kw)
    assert img.resolution == ref.resolution == (16, 10)
    assert img.colorspace == ref.colorspace == "sRGB - Display"
    np.testing.assert_allclose(img.pixels, ref.pixels, atol=1e-6)


def test_missing_sequence_raises(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        forge_io.open(str(tmp_path / "nothing.%04d.exr"))


def test_ari_frame_path_opens_its_clip(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    clip = tmp_path / "A001C001"
    clip.mkdir()
    for n in range(86400, 86405):
        (clip / f"A001C001.{n:07d}.ari").write_bytes(b"")
    stub = ImageMetadata("ACES2065-1", "ACES2065-1", 16, (8, 8), merge_canonical(None))
    monkeypatch.setattr(arri_reader.ArriRawReader, "read_header_only", lambda self, p: stub)
    with forge_io.open(clip / "A001C001.0086402.ari") as src:
        assert src.backend == "sequence"
        assert src.frame_count == 5
        assert src.first_frame == 86400


# ---------- source behaviour (index, close, still) -------------------------


def test_still_source(tmp_path: Path) -> None:
    p = tmp_path / "still.exr"
    _write_exr(p, 0.5)
    with forge_io.open(p) as src:
        assert src.backend == "oiio"
        assert src.frame_count == 1
        np.testing.assert_array_equal(src.frame(0).pixels, read(p).pixels)
        with pytest.raises(IndexError):
            src.frame(1)


def test_index_validation_and_close(tmp_path: Path) -> None:
    d = _make_sequence(tmp_path, [1, 2, 3])
    src = forge_io.open(str(d / "plate.%04d.exr"))
    with pytest.raises(IndexError):
        src.frame(3)
    with pytest.raises(IndexError):
        src.frame(-1)
    with pytest.raises(TypeError):
        src.frame(1.0)  # type: ignore[arg-type]
    with pytest.raises(IndexError):
        src.frames(2, 2)  # validated eagerly
    with pytest.raises(ValueError):
        src.frame(0, max_size=0)
    it = src.frames(0, 3)
    next(it)
    src.close()
    assert src.closed
    with pytest.raises(ValueError, match="closed"):
        src.frame(0)
    with pytest.raises(ValueError, match="closed"):
        next(it)
    src.close()  # idempotent


def test_missing_file_raises(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        forge_io.open(tmp_path / "nope.mov")


# ---------- raw clips: frame() per decode, frames() batched ----------------


class _FakeClipReader(Reader):
    priority = 0

    def __init__(self) -> None:
        self.pixel_calls: list[int] = []
        self.range_calls: list[tuple[int, int]] = []

    def can_read(self, path: Path) -> bool:
        return True

    def read_header_only(self, path: Path) -> ImageMetadata:
        return ImageMetadata(
            "ACES2065-1", "ACES2065-1", 16, (4, 2), merge_canonical(None, frame_count=40)
        )

    def _dec(self, i: int) -> ReaderDecode:
        px = np.full((2, 4, 3), float(i), dtype=np.float32)
        return ReaderDecode(px, "ACES2065-1", 16, (4, 2), merge_canonical(None), {})

    def read_pixels(self, path: Path, **opts: Any) -> ReaderDecode:
        self.pixel_calls.append(opts["frame_index"])
        return self._dec(opts["frame_index"])

    def read_range(self, path: Path, start: int, count: int, **opts: Any) -> Any:
        self.range_calls.append((start, count))
        return (self._dec(i) for i in range(start, start + count))


def test_clip_source_batches_frames(tmp_path: Path) -> None:
    reader = _FakeClipReader()
    no_color: dict[str, Any] = {"working_space": None, "assume_source": None, "ocio_config": None}
    src = _source._ClipSource(tmp_path / "c.mxf", reader, "art-cmd", **no_color)
    assert src.frame_count == 40
    assert src.frame(7).pixels[0, 0, 0] == 7.0
    assert reader.pixel_calls == [7]
    got = [int(im.pixels[0, 0, 0]) for im in src.frames(10, 5)]
    assert got == [10, 11, 12, 13, 14]
    assert reader.range_calls == [(10, 5)]
    assert reader.pixel_calls == [7]  # frames() never fell back to per-frame decode


def test_arri_mxf_range_chunks_art_cmd_calls(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(arri_reader, "_mxf_probe_canonical", lambda p: {"frame_count": 100})
    calls: list[tuple[int, int]] = []

    def run(art: Path, args: Any, cwd: Path) -> None:
        args = list(args)
        start = int(args[args.index("--start") + 1])
        n = int(args[args.index("--duration") + 1])
        calls.append((start, n))
        for k in range(n):
            _write_exr(cwd / f"{k:07d}.exr", value=float(start + k), w=4, h=2)

    monkeypatch.setattr(arri_reader, "_run_art_cmd", run)
    decs = list(arri_reader._decode_range_art_cmd_mxf(tmp_path / "art", tmp_path / "c.mxf", 5, 20))
    assert calls == [(5, 16), (21, 4)]
    assert [float(d.pixels[1, 1, 1]) for d in decs] == [float(i) for i in range(5, 25)]
    assert decs[0].metadata["frame_count"] == 100


def test_arri_mxf_range_errors_on_short_output(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(arri_reader, "_mxf_probe_canonical", lambda p: {})
    monkeypatch.setattr(arri_reader, "_run_art_cmd", lambda art, args, cwd: None)
    with pytest.raises(forge_io.ImageDecodeError, match="expected 3"):
        list(arri_reader._decode_range_art_cmd_mxf(tmp_path / "art", tmp_path / "c.mxf", 0, 3))


def test_red_range_chunks_redline_calls(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    calls: list[tuple[int, int]] = []

    def run(redline: Path, args: Any, cwd: Path, accept_codes: Any = (0,)) -> None:
        args = list(args)
        s, e = int(args[args.index("--start") + 1]), int(args[args.index("--end") + 1])
        calls.append((s, e))
        for n in range(s, e + 1):
            _write_exr(cwd / f"frame.{n:06d}.exr", value=float(n), w=4, h=2)

    monkeypatch.setattr(red_reader, "_run_redline", run)
    decs = list(red_reader._decode_range_redline(tmp_path / "REDline", tmp_path / "c.R3D", 0, 18))
    assert calls == [(0, 15), (16, 17)]
    assert [float(d.pixels[1, 1, 1]) for d in decs] == [float(i) for i in range(18)]


# ---------- movies via PyAV -------------------------------------------------


def _ffmpeg_or_skip() -> Path:
    ffmpeg, ffprobe = ffmpeg_reader._ffmpeg_path(), ffmpeg_reader._ffprobe_path()
    if ffmpeg is None or ffprobe is None:
        pytest.skip("ffmpeg/ffprobe not available")
    return ffmpeg


def _long_gop_h264(ffmpeg: Path, out: Path, frames: int = 72) -> Path:
    subprocess.run(
        [str(ffmpeg), "-v", "error", "-y", "-nostdin", "-f", "lavfi",
         "-i", "testsrc2=size=96x54:rate=24000/1001", "-frames:v", str(frames),
         "-c:v", "libx264", "-g", "24", "-bf", "2", "-pix_fmt", "yuv420p",
         "-timecode", "01:00:00:00", str(out)],
        check=True,
    )  # fmt: skip
    return out


def test_pyav_source_matches_read_in_any_order(tmp_path: Path) -> None:
    pytest.importorskip("av", exc_type=ImportError)
    clip = _long_gop_h264(_ffmpeg_or_skip(), tmp_path / "longgop.mov")
    rng = random.Random(5)
    with forge_io.open(clip) as src:
        assert src.backend == "pyav"
        assert src.frame_count == 72
        meta = forge_io.read_metadata(clip)
        assert src.metadata.metadata["timecode"] == meta.metadata["timecode"] == "01:00:00:00"
        order = [0, 1, 2, 71, 36, 37, 5, 30, 70, 23, 24, 25] + rng.sample(range(72), 8)
        for i in order:
            np.testing.assert_allclose(
                src.frame(i).pixels, read(clip, frame_index=i).pixels, atol=1e-6, err_msg=f"{i}"
            )


def test_pyav_source_steps_without_seeking(tmp_path: Path) -> None:
    pytest.importorskip("av", exc_type=ImportError)
    clip = _long_gop_h264(_ffmpeg_or_skip(), tmp_path / "longgop.mov")
    with forge_io.open(clip) as src:
        src.frame(10)
        seeks = src.seeks
        for i in range(11, 40):
            src.frame(i)
        src.frame(39)  # repeat: served from the last decoded frame
        assert src.seeks == seeks
        src.frame(3)  # backwards: must seek
        assert src.seeks == seeks + 1
        images = list(src.frames(60, 12))
        assert len(images) == 12
        with pytest.raises(IndexError):
            src.frame(72)


def test_pyav_source_max_size(tmp_path: Path) -> None:
    pytest.importorskip("av", exc_type=ImportError)
    clip = _long_gop_h264(_ffmpeg_or_skip(), tmp_path / "longgop.mov")
    with forge_io.open(clip) as src:
        img = src.frame(12, max_size=48)
    ref = read(clip, frame_index=12, max_size=48)
    assert img.resolution == ref.resolution == (48, 27)
    assert img.metadata["resolution"] == (48, 27)
    assert float(np.abs(img.pixels - ref.pixels).mean()) < 0.03


def test_movie_falls_back_to_ffmpeg_without_pyav(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    clip = _long_gop_h264(_ffmpeg_or_skip(), tmp_path / "longgop.mov", frames=12)
    monkeypatch.setattr(_source, "pyav_available", lambda: False)
    with forge_io.open(clip) as src:
        assert src.backend == "ffmpeg"
        assert src.frame_count == 12
        np.testing.assert_array_equal(src.frame(7).pixels, read(clip, frame_index=7).pixels)
        assert len(list(src.frames(9))) == 3


# ---------- live ARRIRAW --------------------------------------------------


def test_live_arriraw_mxf_source(monkeypatch: pytest.MonkeyPatch) -> None:
    private = Path(__file__).resolve().parent / "fixtures" / "private" / "arri_mxf"
    clips = [c for c in sorted(private.glob("*.mxf")) if c.exists()] if private.is_dir() else []
    if not clips or arri_reader._arri_art_path() is None:
        pytest.skip("needs art-cmd and a private ARRIRAW .mxf fixture")
    monkeypatch.setattr(arri_reader, "_arri_sdk_available", lambda: False)
    with forge_io.open(clips[0]) as src:
        assert src.backend == "art-cmd"
        assert src.frame_count == src.metadata.metadata["frame_count"] > 20
        singles = [src.frame(i, max_size=576) for i in (10, 11, 12)]
        batch = list(src.frames(10, 3, max_size=576))
        for a, b in zip(singles, batch, strict=True):
            np.testing.assert_array_equal(a.pixels, b.pixels)
            assert a.source_colorspace == "ACES2065-1"
            assert max(a.resolution) == 576
