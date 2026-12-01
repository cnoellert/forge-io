"""Clip timecode, frame_count and clip identity (issue #6) — synthetic, no backends needed.

Shapes mirror real output captured 2026-11-30 from ALEXA 35 ARRIRAW-in-MXF
(B_0007C015_260705_124713_a1F4M: start 09:06:03:23, 1965 frames per the
camera ALE, the MXF header and editorial's XML) and a V-RAPTOR R3D.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from forge_io._timecode import frames_to_timecode
from forge_io._types import CANONICAL_METADATA_KEYS, CLIP_IDENTITY_KEYS, clip_identity
from forge_io.readers import arri_reader, ffmpeg_reader, red_reader

# ---------- timecode ------------------------------------------------------


@pytest.mark.parametrize(
    ("frame", "fps", "drop", "expected"),
    [
        (786335, 24000 / 1001, False, "09:06:03:23"),  # B_0007C015 clipStartFrameNumber
        (796680, 24000 / 1001, False, "09:13:15:00"),  # B_0008C002
        (0, 24.0, False, "00:00:00:00"),
        (86400 * 25, 25.0, False, "00:00:00:00"),  # wraps at 24h
        (1799, 30000 / 1001, True, "00:00:59;29"),
        (1800, 30000 / 1001, True, "00:01:00;02"),  # ;00 and ;01 dropped
        (17982, 30000 / 1001, True, "00:10:00;00"),  # tenth minute keeps ;00
        (107892, 30000 / 1001, True, "01:00:00;00"),
        (3600, 60000 / 1001, True, "00:01:00;04"),  # 59.94 DF drops 4
        (1800, 24000 / 1001, True, "00:01:15:00"),  # DF ignored off 30/60 bases
    ],
)
def test_frames_to_timecode(frame: int, fps: float, drop: bool, expected: str) -> None:
    assert frames_to_timecode(frame, fps, drop_frame=drop) == expected


def test_frames_to_timecode_rejects_bad_input() -> None:
    with pytest.raises(ValueError):
        frames_to_timecode(-1, 24.0)
    with pytest.raises(ValueError):
        frames_to_timecode(0, 0.0)


# ---------- public shape --------------------------------------------------


def test_frame_count_is_canonical() -> None:
    assert "frame_count" in CANONICAL_METADATA_KEYS


def test_clip_identity_always_has_all_keys_and_blanks_to_none() -> None:
    ident = clip_identity(reel_name="A051", clip_name="")
    assert tuple(ident) == CLIP_IDENTITY_KEYS
    assert ident["reel_name"] == "A051"
    assert ident["clip_name"] is None
    with pytest.raises(KeyError):
        clip_identity(scene="1")


# ---------- ARRI: ART-CMD export -----------------------------------------


def _art_doc(*, start: int | None = 786335, dropframe: bool = False) -> dict[str, Any]:
    clip_sets: list[dict[str, Any]] = [
        {
            "metadataSetName": "Image Size",
            "metadataSetPayload": {"storedSize": {"width": 4608, "height": 3164}},
        },
        {
            "metadataSetName": "Project Rate",
            "metadataSetPayload": {"dropframe": dropframe, "timebase": "24000/1001"},
        },
    ]
    if start is not None:
        clip_sets.append(
            {
                "metadataSetName": "Clip Info",
                # clipDuration reflects the --duration 1 export, not the clip.
                "metadataSetPayload": {"clipDuration": 1, "clipStartFrameNumber": start},
            }
        )
    return {
        "clipBasedMetadataSets": clip_sets,
        "descriptiveMetadataSets": [
            {
                "metadataSetName": "Camera Device",
                "metadataSetPayload": {
                    "cameraModel": "ARRI ALEXA 35",
                    "cameraSerialNumber": "66262",
                },
            },
            {
                "metadataSetName": "Slate Info",
                "metadataSetPayload": {
                    "cameraIndex": "B_",
                    "clipName": "B_0007C015_260705_124713_a1F4M",
                    "clipNumber": 15,
                    "reelName": "B_0007_1F4M",
                    "reelNumber": 7,
                },
            },
        ],
        # Real ALEXA 35 per-frame TC runs 41 s ahead of the clip start: must be ignored.
        "frameBasedMetadata": {"frames": [{"frameNo": 0, "timecode": "09:06:44:23"}]},
    }


def test_arri_timecode_from_clip_start_frame_not_per_frame_tc() -> None:
    canonical = arri_reader._canonical_from_metadata_json(_art_doc())
    assert canonical["timecode"] == "09:06:03:23"
    assert canonical["framerate"] == pytest.approx(24000 / 1001)
    assert canonical["resolution"] == (4608, 3164)
    # clipDuration (1, from the trimmed export) is never promoted to frame_count.
    assert canonical["frame_count"] is None


def test_arri_timecode_none_without_clip_info() -> None:
    assert arri_reader._canonical_from_metadata_json(_art_doc(start=None))["timecode"] is None


def test_arri_clip_identity() -> None:
    assert arri_reader._clip_identity_from_metadata_json(_art_doc()) == {
        "clip_name": "B_0007C015_260705_124713_a1F4M",
        "reel_name": "B_0007_1F4M",
        "camera_index": "B_",
        "camera_serial": "66262",
    }
    assert arri_reader._clip_identity_from_metadata_json({}) == clip_identity()


def _fake_art_cmd(doc: dict[str, Any], seen: list[list[str]]) -> Any:
    def run(art: Path, args: Any, cwd: Path) -> None:
        args = list(args)
        seen.append(args)
        Path(args[args.index("--output") + 1]).write_text(json.dumps(doc))

    return run


def test_arri_export_reads_only_the_first_frame(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """--start 0 --duration 1: a full-clip export took ~4 min over NFS."""
    seen: list[list[str]] = []
    monkeypatch.setattr(arri_reader, "_run_art_cmd", _fake_art_cmd(_art_doc(), seen))
    arri_reader._export_metadata(tmp_path / "art-cmd", str(tmp_path / "clip.mxf"), tmp_path)
    args = seen[0]
    assert args[0] == "export"
    assert args[args.index("--start") + 1] == "0"
    assert args[args.index("--duration") + 1] == "1"


def test_arri_mxf_metadata_combines_art_cmd_and_ffprobe(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(arri_reader, "_run_art_cmd", _fake_art_cmd(_art_doc(), []))
    monkeypatch.setattr(
        arri_reader,
        "_mxf_probe_canonical",
        lambda p: {"timecode": "09:06:03:23", "framerate": 24000 / 1001, "frame_count": 1965},
    )
    meta = arri_reader._metadata_via_art_cmd_mxf(tmp_path / "art-cmd", tmp_path / "c.mxf")
    assert meta.metadata["timecode"] == "09:06:03:23"
    assert meta.metadata["frame_count"] == 1965
    assert meta.raw_header["frame_count"] == 1965
    assert meta.raw_header["clip_identity"]["reel_name"] == "B_0007_1F4M"
    assert meta.raw_header["mxf_timecode"] == "09:06:03:23"


def test_arri_mxf_art_cmd_timecode_wins_header_fills_gaps(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    probe = {"timecode": "01:00:00:00", "framerate": 24000 / 1001, "frame_count": 10}
    monkeypatch.setattr(arri_reader, "_mxf_probe_canonical", lambda p: probe)

    monkeypatch.setattr(arri_reader, "_run_art_cmd", _fake_art_cmd(_art_doc(), []))
    meta = arri_reader._metadata_via_art_cmd_mxf(tmp_path / "art-cmd", tmp_path / "c.mxf")
    assert meta.metadata["timecode"] == "09:06:03:23"
    assert meta.raw_header["mxf_timecode"] == "01:00:00:00"

    monkeypatch.setattr(arri_reader, "_run_art_cmd", _fake_art_cmd(_art_doc(start=None), []))
    meta = arri_reader._metadata_via_art_cmd_mxf(tmp_path / "art-cmd", tmp_path / "c.mxf")
    assert meta.metadata["timecode"] == "01:00:00:00"


def test_arri_mxf_probe_is_lenient_without_ffprobe(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(ffmpeg_reader, "_ffprobe_path", lambda: None)
    assert arri_reader._mxf_probe_canonical(tmp_path / "c.mxf") == {}


def test_arri_mxf_probe_reads_header_timecode_and_duration(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Real ffprobe shape for ALEXA 35 MXF: no codec/dims, TC in format tags."""
    doc = {
        "streams": [
            {
                "codec_type": "video",
                "width": 0,
                "height": 0,
                "r_frame_rate": "24000/1001",
                "duration": "81.956875",
                "duration_ts": 1965,
            }
        ],
        "format": {
            "duration": "81.956875",
            "tags": {"company_name": "ARRI", "timecode": "09:06:03:23"},
        },
    }
    monkeypatch.setattr(ffmpeg_reader, "_ffprobe_path", lambda: tmp_path / "ffprobe")
    monkeypatch.setattr(ffmpeg_reader, "_probe", lambda ffprobe, path: doc)
    assert arri_reader._mxf_probe_canonical(tmp_path / "c.mxf") == {
        "timecode": "09:06:03:23",
        "framerate": pytest.approx(24000 / 1001),
        "frame_count": 1965,
    }


def test_arri_sequence_frame_count_is_sibling_count(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    clip = tmp_path / "A001C001"
    clip.mkdir()
    for n in range(86400, 86412):
        (clip / f"A001C001.{n:07d}.ari").write_bytes(b"")
    (clip / "other.0000001.ari").write_bytes(b"")
    monkeypatch.setattr(arri_reader, "_run_art_cmd", _fake_art_cmd(_art_doc(), []))
    meta = arri_reader._metadata_via_art_cmd(tmp_path / "art", clip / "A001C001.0086405.ari")
    assert meta.metadata["frame_count"] == 12
    assert meta.metadata["timecode"] == "09:06:03:23"


# ---------- ffmpeg containers --------------------------------------------


def test_ffmpeg_frame_count_and_reel_name() -> None:
    doc = {
        "streams": [
            {
                "codec_type": "video",
                "codec_name": "prores",
                "width": 1920,
                "height": 1080,
                "r_frame_rate": "24/1",
                "nb_frames": "48",
            },
            {"codec_type": "data", "tags": {"timecode": "01:00:00:00", "reel_name": "A051"}},
        ],
        "format": {"tags": {}},
    }
    canonical, _res, _bits, raw = ffmpeg_reader._canonical_and_raw(doc, Path("x.mov"))
    assert canonical["frame_count"] == 48
    assert raw["clip_identity"]["reel_name"] == "A051"
    assert raw["clip_identity"]["clip_name"] is None


# ---------- RED -----------------------------------------------------------


def test_red_frame_count_from_total_frames() -> None:
    canonical, _ = red_reader._canonical_from_redline_fields({"Total Frames": "1643"})
    assert canonical["frame_count"] == 1643


@pytest.mark.parametrize(
    "clip_name",
    ["Isolated_Fog_1_4733", "Isolated_Fog_1_4733_001.R3D", "Isolated_Fog_1_4733.r3d"],
)
def test_red_clip_identity_normalizes_segment_name(clip_name: str) -> None:
    ident = red_reader._clip_identity_from_redline_fields(
        {
            "Clip Name": clip_name,
            "CamReelID": "A051",
            "Reel": "051",
            "Camera": "A",
            "Camera PIN": "VRPB1001625",
        }
    )
    assert ident == {
        "clip_name": "Isolated_Fog_1_4733",
        "reel_name": "A051",
        "camera_index": "A",
        "camera_serial": "VRPB1001625",
    }


def test_red_reel_falls_back_to_reel_field() -> None:
    ident = red_reader._clip_identity_from_redline_fields({"Reel": "051"})
    assert ident["reel_name"] == "051"
