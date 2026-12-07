"""Reduced-resolution reads (issue #7): ``read(..., max_size=N)`` across backends."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from forge_io import read, read_frame
from forge_io._resize import fit_pixels, fit_size, validate_max_size
from forge_io.readers import arri_reader, ffmpeg_reader, oiio_reader

oiio = pytest.importorskip("OpenImageIO", exc_type=ImportError)


# ---------- size math -----------------------------------------------------


@pytest.mark.parametrize(
    ("size", "max_size", "expected"),
    [
        ((4608, 3164), 1152, (1152, 791)),  # ALEXA 35 open gate, quarter
        ((1920, 1080), 1152, (1152, 648)),
        ((1080, 1920), 960, (540, 960)),  # portrait: height is the long edge
        ((6144, 3240), 1152, (1152, 608)),  # V-RAPTOR 8K VV
        ((1000, 1000), 10, (10, 10)),
        ((4000, 2), 100, (100, 1)),  # short edge never below 1
        ((1920, 1080), 1920, (1920, 1080)),  # exactly fits
        ((640, 480), 1152, (640, 480)),  # never upscale
        ((640, 480), None, (640, 480)),
    ],
)
def test_fit_size(size: tuple[int, int], max_size: int | None, expected: tuple[int, int]) -> None:
    assert fit_size(*size, max_size) == expected


def test_validate_max_size() -> None:
    assert validate_max_size(None) is None
    assert validate_max_size(1152) == 1152
    assert validate_max_size(np.int64(64)) == 64
    for bad in (0, -5):
        with pytest.raises(ValueError):
            validate_max_size(bad)
    for bad in (True, 1152.0, "1152", 0.25):
        with pytest.raises(TypeError):
            validate_max_size(bad)


def test_fit_pixels_noop_returns_same_array() -> None:
    arr = np.zeros((10, 20, 3), dtype=np.float32)
    assert fit_pixels(arr, 20) is arr
    assert fit_pixels(arr, None) is arr


def test_fit_pixels_box_averages_and_keeps_constants() -> None:
    const = np.full((40, 80, 3), 0.25, dtype=np.float32)
    out = fit_pixels(const, 20)
    assert out.shape == (10, 20, 3)
    assert np.allclose(out, 0.25)
    # 2x2 checker of 0 / 4.0 (a hot highlight) → box filter averages to 1.0, no ringing.
    checker = np.zeros((8, 8, 3), dtype=np.float32)
    checker[::2, ::2] = 4.0
    checker[1::2, 1::2] = 4.0
    out = fit_pixels(checker, 4)
    assert out.shape == (4, 4, 3)
    assert np.allclose(out, 2.0)
    assert out.min() >= 0.0


# ---------- OIIO ----------------------------------------------------------


def _write_exr(path: Path, w: int, h: int, *, mip: bool = False) -> np.ndarray:
    yy, xx = np.mgrid[0:h, 0:w]
    arr = np.stack([xx / w, yy / h, np.full_like(xx, 0.5, dtype=float)], axis=-1).astype(np.float32)
    buf = oiio.ImageBuf(np.ascontiguousarray(arr))
    if mip:
        cfg = oiio.ImageSpec()
        cfg.attribute("maketx:filtername", "box")
        assert oiio.ImageBufAlgo.make_texture(oiio.MakeTxTexture, buf, str(path), cfg)
    else:
        assert buf.write(str(path))
    return arr


def test_oiio_read_max_size(tmp_path: Path) -> None:
    p = tmp_path / "plate.exr"
    full_arr = _write_exr(p, 64, 40)
    img = read(p, max_size=16)
    assert img.pixels.shape == (10, 16, 3)
    assert img.resolution == (16, 10)
    assert img.metadata["resolution"] == (16, 10)
    assert img.pixels.dtype == np.float32
    np.testing.assert_allclose(img.pixels, fit_pixels(full_arr, 16), atol=1e-6)
    # source colour posture unchanged by the resize
    assert img.source_colorspace == read(p).source_colorspace


def test_oiio_max_size_larger_than_image_is_full_res(tmp_path: Path) -> None:
    p = tmp_path / "small.exr"
    _write_exr(p, 32, 20)
    img = read(p, max_size=4096)
    assert img.resolution == (32, 20)
    np.testing.assert_array_equal(img.pixels, read(p).pixels)


def test_oiio_picks_smallest_sufficient_miplevel(tmp_path: Path) -> None:
    p = tmp_path / "mip.exr"
    _write_exr(p, 64, 32, mip=True)  # levels 64x32, 32x16, 16x8, ...
    assert oiio_reader._pick_miplevel(p, 0, None) == 0
    assert oiio_reader._pick_miplevel(p, 0, 64) == 0
    assert oiio_reader._pick_miplevel(p, 0, 32) == 1
    assert oiio_reader._pick_miplevel(p, 0, 20) == 1  # 16 < 20, so stay at 32 and box down
    assert oiio_reader._pick_miplevel(p, 0, 16) == 2
    img = read(p, max_size=20)
    assert img.resolution == (20, 10)


def test_oiio_no_mip_levels_reads_level_zero(tmp_path: Path) -> None:
    p = tmp_path / "flat.exr"
    _write_exr(p, 64, 32)
    assert oiio_reader._pick_miplevel(p, 0, 8) == 0


def test_read_enforces_max_size_when_reader_does_not_reduce(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Readers without a cheap reduction path (RED) still honour the contract via read()."""
    p = tmp_path / "plate.exr"
    _write_exr(p, 64, 40)
    monkeypatch.setattr(oiio_reader, "_fit_buf", lambda buf, max_size: buf)
    img = read(p, max_size=16)
    assert img.resolution == (16, 10)
    assert img.pixels.shape == (10, 16, 3)


def test_read_frame_forwards_max_size(tmp_path: Path) -> None:
    for n in (1001, 1002):
        _write_exr(tmp_path / f"plate.{n:04d}.exr", 64, 40)
    img = read_frame(str(tmp_path / "plate.%04d.exr"), 1002, max_size=32)
    assert img.resolution == (32, 20)


def test_read_rejects_bad_max_size(tmp_path: Path) -> None:
    p = tmp_path / "plate.exr"
    _write_exr(p, 8, 8)
    with pytest.raises(ValueError):
        read(p, max_size=0)


# ---------- ffmpeg --------------------------------------------------------


def test_ffmpeg_scale_filter_only_when_reducing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    cmds: list[list[str]] = []
    monkeypatch.setattr(ffmpeg_reader, "_run", lambda cmd, cwd: cmds.append(cmd))
    ffmpeg_reader._decode_frame(Path("ffmpeg"), Path("a.mov"), 5, tmp_path / "o.png")
    ffmpeg_reader._decode_frame(
        Path("ffmpeg"), Path("a.mov"), 5, tmp_path / "o.png", size=(1152, 648)
    )
    vf0 = cmds[0][cmds[0].index("-vf") + 1]
    vf1 = cmds[1][cmds[1].index("-vf") + 1]
    assert "scale" not in vf0
    assert vf1 == "select=gte(n\\,5),scale=1152:648:flags=area"


def test_live_ffmpeg_max_size(tmp_path: Path) -> None:
    ffmpeg, ffprobe = ffmpeg_reader._ffmpeg_path(), ffmpeg_reader._ffprobe_path()
    if ffmpeg is None or ffprobe is None:
        pytest.skip("ffmpeg/ffprobe not available")
    clip = tmp_path / "ref.mov"
    subprocess.run(
        [str(ffmpeg), "-v", "error", "-y", "-nostdin", "-f", "lavfi",
         "-i", "testsrc2=size=320x180:rate=24", "-frames:v", "12",
         "-c:v", "libx264", "-pix_fmt", "yuv420p", str(clip)],
        check=True,
    )  # fmt: skip
    full = read(clip, frame_index=7)
    small = read(clip, frame_index=7, max_size=160)
    assert small.resolution == (160, 90)
    assert small.metadata["resolution"] == (160, 90)
    assert small.metadata["frame_count"] == full.metadata["frame_count"] == 12
    # same frame, just smaller: close to box-fitting the full decode
    assert float(np.abs(fit_pixels(full.pixels, 160) - small.pixels).mean()) < 0.03


# ---------- ARRI (ART-CMD) ------------------------------------------------


@pytest.fixture
def no_native_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(arri_reader, "_NATIVE_SIZE_CACHE", {})


def _fake_native(monkeypatch: pytest.MonkeyPatch, size: tuple[int, int] | None) -> list[str]:
    calls: list[str] = []

    def export(art: Path, input_arg: str, path: Path) -> dict[str, Any]:
        calls.append(input_arg)
        if size is None:
            return {}
        w, h = size
        return {
            "clipBasedMetadataSets": [
                {
                    "metadataSetName": "Image Size",
                    "metadataSetPayload": {"storedSize": {"width": w, "height": h}},
                }
            ]
        }

    monkeypatch.setattr(arri_reader, "_export_metadata", export)
    return calls


@pytest.mark.usefixtures("no_native_cache")
def test_arri_size_args(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    clip = tmp_path / "c.mxf"
    clip.write_bytes(b"x")
    calls = _fake_native(monkeypatch, (4608, 3164))
    art = tmp_path / "art-cmd"
    assert arri_reader._size_args(art, str(clip), clip, None) == []
    assert calls == []  # no export when not reducing
    assert arri_reader._size_args(art, str(clip), clip, 1152) == ["--output-width", "1152"]
    assert arri_reader._size_args(art, str(clip), clip, 8192) == []  # never upscale
    assert len(calls) == 1  # native size cached per clip


@pytest.mark.usefixtures("no_native_cache")
def test_arri_size_args_portrait_and_unknown(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    clip = tmp_path / "c.mxf"
    clip.write_bytes(b"x")
    _fake_native(monkeypatch, (2000, 4000))
    assert arri_reader._size_args(tmp_path, str(clip), clip, 1000) == ["--output-height", "1000"]
    monkeypatch.setattr(arri_reader, "_NATIVE_SIZE_CACHE", {})
    _fake_native(monkeypatch, None)
    assert arri_reader._size_args(tmp_path, str(clip), clip, 1000) == []


@pytest.mark.usefixtures("no_native_cache")
def test_arri_mxf_decode_passes_output_width(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    clip = tmp_path / "c.mxf"
    clip.write_bytes(b"x")
    _fake_native(monkeypatch, (4608, 3164))
    seen: list[list[str]] = []

    def run(art: Path, args: Any, cwd: Path) -> None:
        seen.append(list(args))
        raise RuntimeError("stop")

    monkeypatch.setattr(arri_reader, "_run_art_cmd", run)
    with pytest.raises(RuntimeError, match="stop"):
        arri_reader._decode_via_art_cmd_mxf(tmp_path / "art", clip, 10, max_size=1152)
    args = seen[0]
    assert args[0] == "process"
    assert args[args.index("--output-width") + 1] == "1152"
    assert args[args.index("--start") + 1] == "10"


def test_live_arriraw_mxf_max_size(monkeypatch: pytest.MonkeyPatch) -> None:
    private = Path(__file__).resolve().parent / "fixtures" / "private" / "arri_mxf"
    clips = sorted(private.glob("*.mxf")) if private.is_dir() else []
    clips = [c for c in clips if c.exists()]
    if not clips or arri_reader._arri_art_path() is None:
        pytest.skip("needs art-cmd and a private ARRIRAW .mxf fixture")
    monkeypatch.setattr(arri_reader, "_arri_sdk_available", lambda: False)
    img = read(clips[0], frame_index=10, max_size=1152)
    assert max(img.resolution) == 1152
    assert img.pixels.shape == (img.resolution[1], img.resolution[0], 3)
    assert img.source_colorspace == "ACES2065-1"
    assert np.all(np.isfinite(img.pixels))
    if clips[0].resolve().name == "B_0007C015_260705_124713_a1F4M.mxf":
        assert img.resolution == (1152, 791)


@pytest.mark.usefixtures("no_native_cache")
def test_arri_sequence_native_size_cached_per_clip(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Every frame of an .ari clip shares one native-size lookup."""
    clip = tmp_path / "A001C001"
    clip.mkdir()
    for n in range(3):
        (clip / f"A001C001.{n:07d}.ari").write_bytes(b"x" * (n + 1))
    calls = _fake_native(monkeypatch, (4448, 3096))

    def run(art: Path, args: Any, cwd: Path) -> None:
        raise RuntimeError("stop")

    monkeypatch.setattr(arri_reader, "_run_art_cmd", run)
    for n in range(3):
        with pytest.raises(RuntimeError, match="stop"):
            arri_reader._decode_via_art_cmd(
                tmp_path / "art", clip / f"A001C001.{n:07d}.ari", max_size=1112
            )
    assert len(calls) == 1
