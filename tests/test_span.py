"""Matched fixtures for transformation 2."""

from __future__ import annotations

import os
import subprocess

import pytest

from boundsmith import astutil
from boundsmith.edits import apply_edits
from boundsmith.transforms import span

from .conftest import FIXTURES, requires_clangxx

CXX_ARGS = ["-std=c++20"]


def _analyse(path: str):
    unit = astutil.parse(path, CXX_ARGS)
    return unit, span.run(unit)


@pytest.fixture(scope="module")
def positive():
    return _analyse(os.path.join(FIXTURES, "span", "must_rewrite.cpp"))


@pytest.fixture(scope="module")
def negative():
    return _analyse(os.path.join(FIXTURES, "span", "must_not_rewrite.cpp"))


# -- must rewrite ---------------------------------------------------------


def test_all_three_eligible_functions_are_candidates(positive):
    _, result = positive
    names = sorted(c.function for c in result.candidates)
    assert names == ["first_or_zero", "sum", "zero_fill"]
    assert result.skipped == [], [s.reason for s in result.skipped]


def test_signature_drops_the_length_parameter(positive):
    _, result = positive
    by_name = {c.function: c for c in result.candidates}
    assert by_name["sum"].replacement == "static int sum(std::span<const int> values)"
    assert by_name["zero_fill"].replacement == "static void zero_fill(std::span<int> out)"


def test_const_is_preserved_in_the_element_type(positive):
    _, result = positive
    by_name = {c.function: c for c in result.candidates}
    assert "std::span<const int>" in by_name["sum"].replacement
    assert "std::span<int>" in by_name["zero_fill"].replacement
    assert "const" not in by_name["zero_fill"].replacement


def test_rewrite_updates_body_call_sites_and_adds_the_include(positive):
    unit, result = positive
    edits = [e for c in result.candidates for e in c.edits]
    rewritten = apply_edits(unit.source, edits).decode()
    assert "#include <span>" in rewritten
    assert "i < values.size()" in rewritten
    assert "i < out.size()" in rewritten
    assert "sum(std::span<const int>(data, 4))" in rewritten
    assert "zero_fill(std::span<int>(data, 4))" in rewritten
    assert "size_t count" not in rewritten


@requires_clangxx
def test_rewritten_program_compiles_and_behaves_identically(positive, tmp_path):
    """The rewrite must be observationally equivalent, not merely well-typed."""
    unit, result = positive
    before = tmp_path / "before.cpp"
    before.write_bytes(unit.source)
    after = tmp_path / "after.cpp"
    after.write_bytes(apply_edits(unit.source, [e for c in result.candidates for e in c.edits]))

    outputs = []
    for src in (before, after):
        binary = tmp_path / (src.stem + ".bin")
        compiled = subprocess.run(
            ["clang++", "-std=c++20", "-w", str(src), "-o", str(binary)],
            capture_output=True,
            text=True,
            check=False,
        )
        assert compiled.returncode == 0, compiled.stderr
        run = subprocess.run([str(binary)], capture_output=True, text=True, check=False)
        assert run.returncode == 0
        outputs.append(run.stdout)

    assert outputs[0] == outputs[1]


# -- must NOT rewrite -----------------------------------------------------


def test_negative_fixture_yields_no_candidates(negative):
    _, result = negative
    assert result.candidates == [], [c.function for c in result.candidates]


@pytest.mark.parametrize(
    ("function", "reason_fragment"),
    [
        ("exported_sum", "internal linkage"),
        ("escaping", "rather than as a subscript base"),
        ("passes_pointer_on", "rather than as a subscript base"),
        ("length_as_value", "not a comparison"),
        ("arithmetic", "rather than as a subscript base"),
        ("variadic", "variadic"),
    ],
)
def test_each_refusal_states_its_reason(negative, function, reason_fragment):
    _, result = negative
    skips = [s for s in result.skipped if s.function == function]
    assert skips, f"expected a skip for {function}()"
    assert any(reason_fragment in s.reason for s in skips), [s.reason for s in skips]


def test_span_pass_is_inert_on_c_translation_units():
    """std::span is C++20; running this pass on C must never propose anything."""
    unit = astutil.parse(os.path.join(FIXTURES, "cstring", "must_rewrite.c"), ["-std=c11"])
    result = span.run(unit)
    assert result.candidates == []
    assert result.skipped == []
