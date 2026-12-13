"""Tests for the verification harness.

The claim boundsmith makes is that it verifies every transformation before
emitting it. A harness that accepted everything would satisfy every other test
in this suite, so these tests inject *deliberately bad* rewrites and assert
they are rejected. Without them the central claim is untested.
"""

from __future__ import annotations

import stat
import textwrap

import pytest

from boundsmith.edits import Edit
from boundsmith.transforms.base import Candidate
from boundsmith.verify import (
    LEVEL_COMPILE,
    LEVEL_FULL,
    LEVEL_NONE,
    VerificationUnavailable,
    Verifier,
)

from .conftest import requires_clang

# A tiny project with a real test suite: pad() copies into a fixed buffer and
# the test checks the observable result.
LIB_C = """\
#include <stdio.h>
#include <string.h>

void pad(char *out, const char *src)
{
    char buf[16];
    strcpy(buf, src);
    snprintf(out, 32, "[%s]", buf);
}

int answer(void)
{
    return 42;
}
"""

TEST_C = """\
#include <assert.h>
#include <string.h>
#include <stdio.h>

void pad(char *out, const char *src);
int answer(void);

int main(void)
{
    char out[32];
    pad(out, "hello");
    assert(strcmp(out, "[hello]") == 0);
    assert(answer() == 42);
    printf("ok\\n");
    return 0;
}
"""


def _make_project(root) -> dict[str, str]:
    paths = {}
    for name, body in (("lib.c", LIB_C), ("test.c", TEST_C)):
        path = root / name
        path.write_text(body)
        paths[name] = str(path)

    runner = root / "run_tests.sh"
    runner.write_text(
        textwrap.dedent(
            """\
            #!/bin/sh
            set -e
            clang -std=c11 -w -o suite lib.c test.c
            ./suite
            """
        )
    )
    runner.chmod(runner.stat().st_mode | stat.S_IEXEC)
    paths["root"] = str(root)
    return paths


def _candidate(path: str, start: int, end: int, text: str, rule: str = "TEST") -> Candidate:
    return Candidate(
        rule=rule,
        path=path,
        line=0,
        column=0,
        function="pad",
        original="<injected>",
        replacement=text,
        edits=[Edit(path=path, start=start, end=end, new_text=text)],
        rationale="deliberately injected by the test suite",
    )


def _offsets_of(path: str, needle: str) -> tuple[int, int]:
    with open(path, "rb") as fh:
        data = fh.read()
    start = data.index(needle.encode())
    return start, start + len(needle)


# -- the compile gate -----------------------------------------------------


@requires_clang
def test_compile_gate_rejects_a_rewrite_that_does_not_compile(tmp_path):
    project = _make_project(tmp_path)
    start, end = _offsets_of(project["lib.c"], 'strcpy(buf, src)')
    bad = _candidate(project["lib.c"], start, end, "strcpy(buf, src, this_is_not_valid")

    with Verifier(project["root"], level=LEVEL_COMPILE) as verifier:
        verifier.run_baseline([project["lib.c"]])
        verifier.verify_candidates([bad])

    assert bad.verdict == "rejected"
    assert "compile gate failed" in bad.verdict_detail


@requires_clang
def test_compile_gate_accepts_a_sound_rewrite(tmp_path):
    project = _make_project(tmp_path)
    start, end = _offsets_of(project["lib.c"], "strcpy(buf, src)")
    good = _candidate(
        project["lib.c"], start, end, 'snprintf(buf, sizeof(buf), "%s", src)'
    )

    with Verifier(project["root"], level=LEVEL_COMPILE) as verifier:
        verifier.run_baseline([project["lib.c"]])
        verifier.verify_candidates([good])

    assert good.verdict == "accepted", good.verdict_detail


# -- the test gate --------------------------------------------------------


@requires_clang
def test_test_gate_rejects_a_rewrite_that_compiles_but_changes_behaviour(tmp_path):
    """The case the compile gate cannot catch.

    This rewrite is perfectly well-typed -- it is the sort of thing a careless
    bounds-retrofit would produce -- but it bounds the copy to 4 bytes instead
    of the buffer's 16, so pad() now yields "[hel]" and the project's own
    assertion fails. Only running the tests catches it.
    """
    project = _make_project(tmp_path)
    start, end = _offsets_of(project["lib.c"], "strcpy(buf, src)")
    wrong_bound = _candidate(
        project["lib.c"], start, end, 'snprintf(buf, 4, "%s", src)'
    )

    with Verifier(
        project["root"], level=LEVEL_FULL, test_cmd="sh run_tests.sh"
    ) as verifier:
        verifier.run_baseline([project["lib.c"]])
        verifier.verify_candidates([wrong_bound])

    assert wrong_bound.verdict == "rejected"
    assert "test gate failed" in wrong_bound.verdict_detail


@requires_clang
def test_compile_gate_alone_would_have_accepted_that_same_bad_rewrite(tmp_path):
    """Proves the test gate earns its keep rather than duplicating the first."""
    project = _make_project(tmp_path)
    start, end = _offsets_of(project["lib.c"], "strcpy(buf, src)")
    wrong_bound = _candidate(project["lib.c"], start, end, 'snprintf(buf, 4, "%s", src)')

    with Verifier(project["root"], level=LEVEL_COMPILE) as verifier:
        verifier.run_baseline([project["lib.c"]])
        verifier.verify_candidates([wrong_bound])

    assert wrong_bound.verdict == "accepted"


@requires_clang
def test_test_gate_accepts_a_behaviour_preserving_rewrite(tmp_path):
    project = _make_project(tmp_path)
    start, end = _offsets_of(project["lib.c"], "strcpy(buf, src)")
    good = _candidate(project["lib.c"], start, end, 'snprintf(buf, sizeof(buf), "%s", src)')

    with Verifier(project["root"], level=LEVEL_FULL, test_cmd="sh run_tests.sh") as verifier:
        verifier.run_baseline([project["lib.c"]])
        verifier.verify_candidates([good])

    assert good.verdict == "accepted", good.verdict_detail


# -- the baseline ---------------------------------------------------------


@requires_clang
def test_a_project_that_already_fails_its_tests_cannot_be_verified(tmp_path):
    """Without a passing baseline, a gate failure proves nothing about a rewrite."""
    project = _make_project(tmp_path)
    broken = tmp_path / "test.c"
    broken.write_text(TEST_C.replace("answer() == 42", "answer() == 43"))

    with (
        Verifier(project["root"], level=LEVEL_FULL, test_cmd="sh run_tests.sh") as verifier,
        pytest.raises(VerificationUnavailable) as excinfo,
    ):
        verifier.run_baseline([project["lib.c"]])

    assert "pristine project does not pass its own gates" in str(excinfo.value)


# -- isolation ------------------------------------------------------------


@requires_clang
def test_verification_never_touches_the_real_project(tmp_path):
    project = _make_project(tmp_path)
    with open(project["lib.c"], "rb") as fh:
        original = fh.read()

    start, end = _offsets_of(project["lib.c"], "strcpy(buf, src)")
    candidate = _candidate(project["lib.c"], start, end, 'snprintf(buf, 4, "%s", src)')

    with Verifier(project["root"], level=LEVEL_FULL, test_cmd="sh run_tests.sh") as verifier:
        verifier.run_baseline([project["lib.c"]])
        verifier.verify_candidates([candidate])

    with open(project["lib.c"], "rb") as fh:
        assert fh.read() == original, "the harness must work on a copy, never in place"


@requires_clang
def test_a_rejected_candidate_does_not_contaminate_the_next_one(tmp_path):
    """Each candidate must be verified against pristine source, not against
    the residue of the previous one."""
    project = _make_project(tmp_path)
    start, end = _offsets_of(project["lib.c"], "strcpy(buf, src)")

    broken = _candidate(project["lib.c"], start, end, "strcpy(buf, src", rule="BROKEN")
    fine = _candidate(
        project["lib.c"], start, end, 'snprintf(buf, sizeof(buf), "%s", src)', rule="FINE"
    )

    with Verifier(project["root"], level=LEVEL_FULL, test_cmd="sh run_tests.sh") as verifier:
        verifier.run_baseline([project["lib.c"]])
        verifier.verify_candidates([broken, fine])

    assert broken.verdict == "rejected"
    assert fine.verdict == "accepted", fine.verdict_detail


@requires_clang
def test_timeout_is_reported_as_a_rejection_not_a_pass(tmp_path):
    project = _make_project(tmp_path)
    start, end = _offsets_of(project["lib.c"], "strcpy(buf, src)")
    candidate = _candidate(project["lib.c"], start, end, 'snprintf(buf, sizeof(buf), "%s", src)')

    with Verifier(
        project["root"], level=LEVEL_FULL, test_cmd="sleep 30", timeout=1
    ) as verifier:
        verifier.baseline = None
        result = verifier.verify(candidate.edits)

    assert not result.ok
    assert "timed out" in result.detail


# -- the honest escape hatch ---------------------------------------------


def test_verify_none_marks_candidates_unverified_rather_than_accepted(tmp_path):
    """--verify none must never silently label an unchecked rewrite as verified."""
    project = _make_project(tmp_path)
    start, end = _offsets_of(project["lib.c"], "strcpy(buf, src)")
    candidate = _candidate(project["lib.c"], start, end, "total nonsense ((")

    with Verifier(project["root"], level=LEVEL_NONE) as verifier:
        result = verifier.verify(candidate.edits)

    assert result.ok  # no gates ran, so nothing can have failed
    assert [g.detail for g in result.gates] == ["disabled"]
    # The CLI is what turns this into an "unverified" verdict; the harness's
    # job is to be explicit that it checked nothing.


@requires_clang
def test_combined_set_is_verified_together(tmp_path):
    """Two rewrites that each compile alone but break together must not both
    be emitted.

    Each candidate inserts a definition of the same helper at a different
    point in the file, so the edits do not overlap and each one compiles on
    its own -- but applied together they are a redefinition. Only verifying
    the accepted set as a whole catches this.
    """
    project = _make_project(tmp_path)
    lib = project["lib.c"]

    at_top, _ = _offsets_of(lib, "#include <stdio.h>")
    second = _candidate(
        lib, at_top, at_top, "static int helper(void){return 1;}\n", rule="B"
    )
    before_answer, _ = _offsets_of(lib, "int answer(void)")
    third = _candidate(
        lib, before_answer, before_answer, "static int helper(void){return 2;}\n", rule="C"
    )

    with Verifier(project["root"], level=LEVEL_COMPILE) as verifier:
        verifier.run_baseline([lib])
        verifier.verify_candidates([second, third])

    assert second.verdict == "rejected"
    assert third.verdict == "rejected"
    assert "does not verify together" in second.verdict_detail


@requires_clang
def test_two_rewrites_of_the_same_bytes_are_rejected_not_crashed(tmp_path):
    """Overlapping edits are a conflict to report, not an exception to raise."""
    project = _make_project(tmp_path)
    lib = project["lib.c"]
    start, end = _offsets_of(lib, "strcpy(buf, src)")

    one = _candidate(lib, start, end, 'snprintf(buf, sizeof(buf), "%s", src)', rule="A")
    two = _candidate(lib, start, end, "memcpy(buf, src, sizeof(buf))", rule="B")

    with Verifier(project["root"], level=LEVEL_COMPILE) as verifier:
        verifier.run_baseline([lib])
        verifier.verify_candidates([one, two])

    assert one.verdict == "rejected"
    assert two.verdict == "rejected"
    assert "conflicting rewrites" in one.verdict_detail


# -- the vacuous-gate guard ----------------------------------------------


@requires_clang
def test_a_stale_configured_build_directory_is_refused(tmp_path):
    """A gate that tests the original tree would pass everything.

    A configured build directory records absolute paths. Copied into the
    workspace it still refers to the real project, so the test command would
    rebuild and test unmodified sources and every candidate would "pass".
    That is worse than no gate at all, so it must be a hard error.
    """
    project = _make_project(tmp_path)
    build = tmp_path / "build"
    build.mkdir()
    (build / "CMakeCache.txt").write_text(
        f"CMAKE_HOME_DIRECTORY:INTERNAL={tmp_path}\n"
    )

    with (
        Verifier(project["root"], level=LEVEL_FULL, test_cmd="sh run_tests.sh") as verifier,
        pytest.raises(VerificationUnavailable) as excinfo,
    ):
        verifier.run_baseline([project["lib.c"]])

    message = str(excinfo.value)
    assert "build and test the ORIGINAL sources" in message
    assert "bs-verify" in message, "the error must say how to fix it"


@requires_clang
def test_a_build_directory_with_no_absolute_paths_is_fine(tmp_path):
    project = _make_project(tmp_path)
    build = tmp_path / "build"
    build.mkdir()
    (build / "CMakeCache.txt").write_text("CMAKE_HOME_DIRECTORY:INTERNAL=.\n")

    with Verifier(project["root"], level=LEVEL_FULL, test_cmd="sh run_tests.sh") as verifier:
        result = verifier.run_baseline([project["lib.c"]])

    assert result.ok


@requires_clang
def test_the_guard_does_not_fire_at_compile_level(tmp_path):
    """The compile gate recompiles the mirrored file directly, so a stale
    build directory cannot make it vacuous."""
    project = _make_project(tmp_path)
    build = tmp_path / "build"
    build.mkdir()
    (build / "CMakeCache.txt").write_text(f"CMAKE_HOME_DIRECTORY:INTERNAL={tmp_path}\n")

    with Verifier(project["root"], level=LEVEL_COMPILE) as verifier:
        assert verifier.run_baseline([project["lib.c"]]).ok
