"""Decoder binary discovery (issue #8): env override → PATH → interpreter dirs → globs."""

from __future__ import annotations

import stat
import sys
from pathlib import Path

import pytest

from forge_io import _discovery, read
from forge_io._discovery import find_binary, interpreter_bin_dirs
from forge_io.exceptions import ArriSdkUnavailableError, FFmpegUnavailableError
from forge_io.readers.arri_reader import (
    FORGE_ARRI_ART_PATH_ENV,
    FORGE_ARRI_SDK_PATH_ENV,
    _arri_art_path,
)
from forge_io.readers.ffmpeg_reader import (
    FORGE_FFMPEG_PATH_ENV,
    FORGE_FFPROBE_PATH_ENV,
    _ffmpeg_path,
    _ffprobe_path,
)

ENV = "FORGE_TEST_TOOL_PATH"


def _make_exe(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\nexit 0\n")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


@pytest.fixture
def isolated(monkeypatch: pytest.MonkeyPatch, no_auto_discovery: None) -> pytest.MonkeyPatch:
    monkeypatch.delenv(ENV, raising=False)
    return monkeypatch


# ---------- env override -------------------------------------------------


def test_env_override_wins_over_path(isolated: pytest.MonkeyPatch, tmp_path: Path) -> None:
    fake = _make_exe(tmp_path / "env" / "tool")
    isolated.setattr(_discovery.shutil, "which", lambda name: "/usr/bin/" + name)
    isolated.setenv(ENV, str(fake))
    assert find_binary("tool", ENV).path == fake


def test_invalid_env_override_is_authoritative(
    isolated: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A set-but-bad override does not silently fall through to another copy."""
    on_path = _make_exe(tmp_path / "bin" / "tool")
    isolated.setattr(_discovery.shutil, "which", lambda name: str(on_path))
    isolated.setenv(ENV, str(tmp_path / "missing"))
    found = find_binary("tool", ENV)
    assert found.path is None
    assert ENV in found.describe()
    assert "authoritative" in found.describe()


# ---------- PATH + interpreter dirs --------------------------------------


def test_path_wins_over_interpreter_dir(isolated: pytest.MonkeyPatch, tmp_path: Path) -> None:
    on_path = _make_exe(tmp_path / "path" / "tool")
    _make_exe(tmp_path / "env" / "tool")
    isolated.setattr(_discovery.shutil, "which", lambda name: str(on_path))
    isolated.setattr(_discovery, "interpreter_bin_dirs", lambda: [tmp_path / "env"])
    assert find_binary("tool", ENV).path == on_path


def test_interpreter_dir_found_when_not_on_path(
    isolated: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The Flame/hook case: conda env's bin holds ffmpeg but isn't on PATH."""
    env_bin = tmp_path / "envs" / "forge" / "bin"
    _make_exe(env_bin / "tool")
    isolated.setattr(_discovery, "interpreter_bin_dirs", lambda: [tmp_path / "nope", env_bin])
    found = find_binary("tool", ENV)
    assert found.path == env_bin / "tool"
    assert str(tmp_path / "nope" / "tool") in found.searched


def test_interpreter_dir_skips_non_executable(
    isolated: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    (tmp_path / "tool").write_text("not executable")
    isolated.setattr(_discovery, "interpreter_bin_dirs", lambda: [tmp_path])
    assert find_binary("tool", ENV).path is None


def test_interpreter_bin_dirs_cover_executable_and_prefix() -> None:
    dirs = interpreter_bin_dirs()
    assert Path(sys.executable).resolve().parent in dirs
    if sys.platform != "win32":
        assert Path(sys.prefix) / "bin" in dirs


# ---------- install globs ------------------------------------------------


def test_glob_picks_highest_version(isolated: pytest.MonkeyPatch, tmp_path: Path) -> None:
    for v in ("1.0.0", "1.10.0", "1.2.0"):
        _make_exe(tmp_path / f"art-cmd_{v}_macos_universal" / "bin" / "tool")
    isolated.setattr(_discovery, "INSTALL_GLOBS", {"tool": (str(tmp_path / "art-cmd_*/bin/tool"),)})
    found = find_binary("tool", ENV)
    assert found.path == tmp_path / "art-cmd_1.10.0_macos_universal" / "bin" / "tool"


def test_glob_skips_non_executable(isolated: pytest.MonkeyPatch, tmp_path: Path) -> None:
    newer = tmp_path / "art-cmd_2.0.0" / "bin" / "tool"
    newer.parent.mkdir(parents=True)
    newer.write_text("not executable")
    older = _make_exe(tmp_path / "art-cmd_1.0.0" / "bin" / "tool")
    isolated.setattr(_discovery, "INSTALL_GLOBS", {"tool": (str(tmp_path / "art-cmd_*/bin/tool"),)})
    assert find_binary("tool", ENV).path == older


def test_glob_with_no_matches_is_none(isolated: pytest.MonkeyPatch, tmp_path: Path) -> None:
    pattern = str(tmp_path / "art-cmd_*/bin/tool")
    isolated.setattr(_discovery, "INSTALL_GLOBS", {"tool": (pattern,)})
    found = find_binary("tool", ENV)
    assert found.path is None
    assert pattern in found.searched


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS /Applications bundle glob")
def test_default_art_cmd_glob_on_macos() -> None:
    assert "/Applications/art-cmd_*/bin/art-cmd" in _discovery.INSTALL_GLOBS["art-cmd"]


# ---------- reader wiring + error text -----------------------------------


def test_art_cmd_found_from_applications_glob(
    isolated: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    isolated.delenv(FORGE_ARRI_ART_PATH_ENV, raising=False)
    art = _make_exe(tmp_path / "art-cmd_1.0.0_macos_universal" / "bin" / "art-cmd")
    isolated.setattr(
        _discovery, "INSTALL_GLOBS", {"art-cmd": (str(tmp_path / "art-cmd_*/bin/art-cmd"),)}
    )
    assert _arri_art_path() == art


def test_ffmpeg_found_next_to_interpreter(isolated: pytest.MonkeyPatch, tmp_path: Path) -> None:
    isolated.delenv(FORGE_FFMPEG_PATH_ENV, raising=False)
    isolated.delenv(FORGE_FFPROBE_PATH_ENV, raising=False)
    ffmpeg = _make_exe(tmp_path / "ffmpeg")
    ffprobe = _make_exe(tmp_path / "ffprobe")
    isolated.setattr(_discovery, "interpreter_bin_dirs", lambda: [tmp_path])
    assert _ffmpeg_path() == ffmpeg
    assert _ffprobe_path() == ffprobe


def test_ffmpeg_error_lists_searched_locations(
    isolated: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    isolated.delenv(FORGE_FFMPEG_PATH_ENV, raising=False)
    isolated.delenv(FORGE_FFPROBE_PATH_ENV, raising=False)
    isolated.setattr(_discovery, "interpreter_bin_dirs", lambda: [tmp_path / "envbin"])
    clip = tmp_path / "clip.mov"
    clip.write_bytes(b"\x00")
    with pytest.raises(FFmpegUnavailableError) as ei:
        read(clip)
    msg = str(ei.value)
    assert "PATH" in msg
    assert str(tmp_path / "envbin" / "ffmpeg") in msg
    assert str(tmp_path / "envbin" / "ffprobe") in msg
    assert FORGE_FFMPEG_PATH_ENV in msg


def test_arri_error_lists_searched_locations(
    isolated: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    isolated.delenv(FORGE_ARRI_SDK_PATH_ENV, raising=False)
    isolated.delenv(FORGE_ARRI_ART_PATH_ENV, raising=False)
    pattern = str(tmp_path / "art-cmd_*/bin/art-cmd")
    isolated.setattr(_discovery, "INSTALL_GLOBS", {"art-cmd": (pattern,)})
    clip = tmp_path / "clip.ari"
    clip.write_bytes(b"")
    with pytest.raises(ArriSdkUnavailableError) as ei:
        read(clip)
    msg = str(ei.value)
    assert pattern in msg
    assert FORGE_ARRI_ART_PATH_ENV in msg
