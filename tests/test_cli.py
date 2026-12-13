"""End-to-end CLI behaviour, especially the never-modify-without---apply rule."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys

import pytest

from .conftest import FIXTURES, requires_clang

SAMPLE = """\
#include <stdio.h>
#include <string.h>

void label(const char *src)
{
    char buf[32];
    strcpy(buf, src);
    printf("%s\\n", buf);
}

void unknown(char *dst, const char *src)
{
    strcpy(dst, src);
}
"""


def _read(path: str) -> bytes:
    with open(path, "rb") as fh:
        return fh.read()


def _text(path: str) -> str:
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def _cli(*args: str, cwd: str | None = None) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    env["PYTHONPATH"] = os.path.join(root, "src") + os.pathsep + env.get("PYTHONPATH", "")
    return subprocess.run(
        [sys.executable, "-m", "boundsmith.cli", *args],
        capture_output=True,
        text=True,
        cwd=cwd,
        env=env,
        check=False,
    )


@pytest.fixture
def project(tmp_path):
    path = tmp_path / "lib.c"
    path.write_text(SAMPLE)
    return tmp_path, str(path)


@requires_clang
def test_check_mode_is_the_default_and_changes_nothing(project):
    root, path = project
    before = _read(path)
    result = _cli(path, "--no-colour", cwd=str(root))
    assert result.returncode == 0, result.stderr
    assert "VERIFIED (1)" in result.stdout
    assert _read(path) == before


@requires_clang
def test_diff_mode_prints_a_patch_but_changes_nothing(project):
    root, path = project
    before = _read(path)
    result = _cli(path, "--diff", "--no-colour", cwd=str(root))
    assert result.returncode == 0, result.stderr
    assert "--- a/lib.c" in result.stdout
    assert '+    snprintf(buf, sizeof(buf), "%s", src);' in result.stdout
    assert "-    strcpy(buf, src);" in result.stdout
    assert _read(path) == before, "--diff must never write to disk"


@requires_clang
def test_diff_output_is_a_patch_that_git_apply_accepts(project, tmp_path):
    root, path = project
    result = _cli(path, "--diff", "--no-colour", cwd=str(root))
    patch = tmp_path / "p.diff"
    patch.write_text(result.stdout)

    repo = tmp_path / "repo"
    repo.mkdir()
    shutil.copyfile(path, repo / "lib.c")
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    applied = subprocess.run(
        ["git", "apply", "--check", str(patch)], cwd=repo, capture_output=True, text=True
    )
    assert applied.returncode == 0, applied.stderr


@requires_clang
def test_apply_mode_writes_only_the_verified_rewrite(project):
    root, path = project
    result = _cli(path, "--apply", "--no-colour", cwd=str(root))
    assert result.returncode == 0, result.stderr
    after = _text(path)
    assert 'snprintf(buf, sizeof(buf), "%s", src)' in after
    # The unknown-size case must still be the original unchecked call.
    assert "strcpy(dst, src)" in after


@requires_clang
def test_apply_is_idempotent(project):
    root, path = project
    _cli(path, "--apply", "--no-colour", cwd=str(root))
    once = _read(path)
    _cli(path, "--apply", "--no-colour", cwd=str(root))
    assert _read(path) == once


@requires_clang
def test_json_report_carries_verdicts_and_skip_reasons(project):
    root, path = project
    result = _cli(path, "--json", "--no-colour", cwd=str(root))
    payload = json.loads(result.stdout)
    assert payload["summary"]["verified"] == 1
    assert payload["summary"]["skipped"] == 1
    assert payload["candidates"][0]["verdict"] == "accepted"
    assert "function parameter" in payload["skipped"][0]["reason"]


def test_verify_none_reports_unverified_rather_than_verified(project):
    root, path = project
    result = _cli(path, "--verify", "none", "--json", "--no-colour", cwd=str(root))
    payload = json.loads(result.stdout)
    assert payload["summary"]["verified"] == 0
    assert payload["summary"]["unverified"] == 1
    assert payload["candidates"][0]["verdict"] == "unverified"


def test_unknown_pass_is_an_error(project):
    root, path = project
    result = _cli(path, "--passes", "nope", cwd=str(root))
    assert result.returncode == 2
    assert "unknown pass" in result.stderr


def test_no_sources_is_an_error(tmp_path):
    result = _cli(str(tmp_path), cwd=str(tmp_path))
    assert result.returncode == 2
    assert "no C/C++ sources" in result.stderr


@requires_clang
def test_directory_walk_finds_sources(tmp_path):
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "a.c").write_text(SAMPLE)
    result = _cli(str(tmp_path), "--no-colour", cwd=str(tmp_path))
    assert result.returncode == 0, result.stderr
    assert "VERIFIED (1)" in result.stdout


@requires_clang
def test_skip_reasons_are_always_shown_in_check_mode(project):
    """A refusal is output, not a silent omission."""
    root, path = project
    result = _cli(path, "--no-colour", "-v", cwd=str(root))
    assert "SKIPPED -- NOT REWRITTEN (1)" in result.stdout
    assert "C adjusts array parameters to pointers" in result.stdout


@requires_clang
def test_must_not_rewrite_fixture_yields_nothing_through_the_cli(tmp_path):
    """The whole pipeline, not just the pass, must refuse these."""
    src = os.path.join(FIXTURES, "cstring", "must_not_rewrite.c")
    dst = tmp_path / "must_not_rewrite.c"
    shutil.copyfile(src, dst)
    before = dst.read_bytes()

    result = _cli(str(dst), "--apply", "--json", "--no-colour", cwd=str(tmp_path))
    payload = json.loads(result.stdout)
    assert payload["summary"]["candidates"] == 0
    assert payload["summary"]["skipped"] == 10
    assert dst.read_bytes() == before
