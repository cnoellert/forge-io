from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

FIXTURES = Path(__file__).resolve().parent / "fixtures"


@pytest.fixture(scope="session")
def fixtures_dir() -> Path:
    FIXTURES.mkdir(parents=True, exist_ok=True)
    gen = FIXTURES / "generate_fixtures.py"
    subprocess.run(
        [sys.executable, str(gen)],
        cwd=str(FIXTURES.parent.parent),
        check=True,
        capture_output=True,
        text=True,
    )
    return FIXTURES


@pytest.fixture
def no_auto_discovery(monkeypatch: pytest.MonkeyPatch) -> None:
    """Disable PATH / interpreter-dir / install-glob discovery for decoder binaries.

    Lets "binary unavailable" tests pass on machines (like a dev Mac) that
    really do have ffmpeg in the env or art-cmd under /Applications.
    """
    from forge_io import _discovery

    monkeypatch.setattr(_discovery.shutil, "which", lambda name: None)
    monkeypatch.setattr(_discovery, "interpreter_bin_dirs", lambda: [])
    monkeypatch.setattr(_discovery, "INSTALL_GLOBS", {})
