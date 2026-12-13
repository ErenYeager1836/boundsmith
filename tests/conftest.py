from __future__ import annotations

import os
import shutil
import subprocess

import pytest

FIXTURES = os.path.join(os.path.dirname(__file__), "fixtures")


def _have(tool: str) -> bool:
    return shutil.which(tool) is not None


requires_clang = pytest.mark.skipif(
    not _have("clang"), reason="the compile gate needs a clang driver on PATH"
)
requires_clangxx = pytest.mark.skipif(
    not _have("clang++"), reason="the C++ compile gate needs clang++ on PATH"
)


@pytest.fixture(scope="session")
def fixtures_dir() -> str:
    return FIXTURES


@pytest.fixture
def workdir(tmp_path):
    """A writable copy of a fixture, so tests never mutate the repository."""

    def _copy(relative: str) -> str:
        src = os.path.join(FIXTURES, relative)
        dst = tmp_path / os.path.basename(relative)
        shutil.copyfile(src, dst)
        return str(dst)

    return _copy


def run_cli(args: list[str]) -> subprocess.CompletedProcess:
    """Invoke the CLI in-process-equivalent form, capturing output."""
    import sys

    return subprocess.run(
        [sys.executable, "-m", "boundsmith.cli", *args],
        capture_output=True,
        text=True,
        check=False,
    )
