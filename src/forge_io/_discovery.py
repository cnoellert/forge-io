"""Locate user-installed decoder binaries (ffmpeg, ffprobe, art-cmd).

forge-io bundles none of its external decoders. Processes started by Flame or
a hook often run with a minimal ``PATH`` that misses where those binaries
actually live (a conda env's ``bin``, an ``/Applications`` bundle), so
discovery looks in a few well-known places before giving up.

Search order for each binary:

1. The override env var (e.g. ``FORGE_FFMPEG_PATH``). **When it is set it is
   authoritative**: a missing or non-executable target yields ``None`` rather
   than silently falling through to some other copy of the binary.
2. ``PATH`` (``shutil.which``).
3. Next to the running interpreter: ``Path(sys.executable).parent`` and
   ``sys.prefix``'s ``bin`` (``Library/bin`` + ``Scripts`` on Windows). This
   finds ffmpeg installed into the same conda env as forge-io.
4. Per-binary install globs (e.g. ``/Applications/art-cmd_*/bin/art-cmd`` on
   macOS); when several match, the highest version wins.

Every function returns the locations it checked so ``*UnavailableError``
messages can say where forge-io looked.
"""

from __future__ import annotations

import os
import re
import shutil
import sys
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

# Glob roots for vendor bundles, keyed by binary name. Module-level so tests
# can point them at a temp dir.
INSTALL_GLOBS: dict[str, tuple[str, ...]] = {
    "art-cmd": ("/Applications/art-cmd_*/bin/art-cmd",) if sys.platform == "darwin" else (),
}

_VERSION_RE = re.compile(r"(\d+(?:\.\d+)+)")


@dataclass(frozen=True, slots=True)
class Discovery:
    """Result of a binary search: the path found (or ``None``) and where we looked."""

    path: Path | None
    searched: tuple[str, ...] = field(default_factory=tuple)

    def describe(self) -> str:
        """Human-readable list of searched locations, for error messages."""
        return "\n".join(f"  - {s}" for s in self.searched)


def _is_executable(p: Path) -> bool:
    return p.is_file() and os.access(p, os.X_OK)


def interpreter_bin_dirs() -> list[Path]:
    """Directories next to the running Python where env-installed tools live."""
    dirs: list[Path] = []
    try:
        dirs.append(Path(sys.executable).resolve().parent)
    except (OSError, RuntimeError):
        pass
    prefix = Path(sys.prefix)
    if os.name == "nt":
        dirs += [prefix / "Library" / "bin", prefix / "Scripts", prefix]
    else:
        dirs.append(prefix / "bin")
    out: list[Path] = []
    for d in dirs:
        if d not in out:
            out.append(d)
    return out


def _exe_name(name: str) -> str:
    return f"{name}.exe" if os.name == "nt" else name


def _version_key(p: Path) -> tuple[tuple[int, ...], str]:
    """Sort key: the first dotted version in the path (highest wins), then the path."""
    m = _VERSION_RE.search(str(p))
    nums = tuple(int(x) for x in m.group(1).split(".")) if m else ()
    return nums, str(p)


def _glob_newest(patterns: Iterable[str]) -> tuple[list[Path], list[str]]:
    """Expand absolute glob patterns; return executable matches newest-first."""
    hits: list[Path] = []
    searched: list[str] = []
    for pattern in patterns:
        searched.append(pattern)
        anchor = Path(pattern).anchor or "/"
        rel = str(Path(pattern).relative_to(anchor)) if Path(pattern).is_absolute() else pattern
        try:
            hits += [p for p in Path(anchor).glob(rel) if _is_executable(p)]
        except OSError:
            continue
    hits.sort(key=_version_key, reverse=True)
    return hits, searched


def find_binary(name: str, env_var: str) -> Discovery:
    """Find ``name`` via ``env_var`` → PATH → interpreter dirs → install globs."""
    env_path = os.environ.get(env_var)
    if env_path:
        p = Path(env_path).expanduser()
        state = "found" if _is_executable(p) else "missing or not executable"
        return Discovery(
            path=p if _is_executable(p) else None,
            searched=(f"${env_var}={env_path} ({state}; env override is authoritative)",),
        )

    searched: list[str] = [f"${env_var} (unset)"]

    on_path = shutil.which(name)
    searched.append("PATH")
    if on_path:
        return Discovery(path=Path(on_path), searched=tuple(searched))

    for d in interpreter_bin_dirs():
        candidate = d / _exe_name(name)
        searched.append(str(candidate))
        if _is_executable(candidate):
            return Discovery(path=candidate, searched=tuple(searched))

    hits, globbed = _glob_newest(INSTALL_GLOBS.get(name, ()))
    searched += globbed
    if hits:
        return Discovery(path=hits[0], searched=tuple(searched))

    return Discovery(path=None, searched=tuple(searched))


__all__ = ["INSTALL_GLOBS", "Discovery", "find_binary", "interpreter_bin_dirs"]
