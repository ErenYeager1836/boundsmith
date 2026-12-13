"""Matched fixtures for transformation 1.

The must-rewrite and must-not-rewrite files are near-identical twins. Pinning
both directions is the point: a change that makes boundsmith rewrite one of
the must-not cases is a correctness regression, not a coverage improvement.
"""

from __future__ import annotations

import os

import pytest

from boundsmith import astutil
from boundsmith.edits import apply_edits
from boundsmith.transforms import cstring

from .conftest import FIXTURES


def _analyse(path: str):
    unit = astutil.parse(path, ["-std=c11"])
    return unit, cstring.run(unit)


@pytest.fixture(scope="module")
def positive():
    path = os.path.join(FIXTURES, "cstring", "must_rewrite.c")
    return _analyse(path)


@pytest.fixture(scope="module")
def negative():
    path = os.path.join(FIXTURES, "cstring", "must_not_rewrite.c")
    return _analyse(path)


# -- must rewrite ---------------------------------------------------------


def test_every_unchecked_call_in_positive_fixture_is_a_candidate(positive):
    _, result = positive
    assert result.skipped == [], (
        "must_rewrite.c should contain no skips; got: "
        + "; ".join(f"L{s.line}: {s.reason}" for s in result.skipped)
    )
    assert len(result.candidates) == 11


def test_positive_fixture_covers_each_rule(positive):
    _, result = positive
    rules = {c.rule for c in result.candidates}
    assert rules == {"BS001", "BS002", "BS003"}


@pytest.mark.parametrize(
    ("line_contains", "expected"),
    [
        ("strcpy(buf, src)", 'snprintf(buf, sizeof(buf), "%s", src)'),
        ("strcpy(cfg->name, src)", 'snprintf(cfg->name, sizeof(cfg->name), "%s", src)'),
        ("strcpy(cfg.host, src)", 'snprintf(cfg.host, sizeof(cfg.host), "%s", src)'),
        ("strcat(buf, src)", "strncat(buf, src, sizeof(buf) - strlen(buf) - 1)"),
        ("sprintf(buf,", 'snprintf(buf, sizeof(buf), "%s-%d", src, id)'),
        ("strcpy(g_label, src)", 'snprintf(g_label, sizeof(g_label), "%s", src)'),
    ],
)
def test_exact_replacement_text(positive, line_contains, expected):
    _, result = positive
    matches = [c for c in result.candidates if c.original.startswith(line_contains[:12])]
    assert matches, f"no candidate for {line_contains!r}"
    assert any(c.replacement == expected for c in matches), [c.replacement for c in matches]


def test_bound_is_sizeof_not_a_hardcoded_literal(positive):
    """A literal bound silently rots when the declaration changes."""
    _, result = positive
    for candidate in result.candidates:
        assert "sizeof(" in candidate.replacement, candidate.replacement


def test_known_sizes_are_reported_in_the_rationale(positive):
    _, result = positive
    sizes = {c.rationale for c in result.candidates}
    assert any("32 bytes" in r for r in sizes)
    assert any("64 bytes" in r for r in sizes)


# -- must NOT rewrite -----------------------------------------------------


def test_negative_fixture_yields_no_candidates_at_all(negative):
    _, result = negative
    assert result.candidates == [], (
        "must_not_rewrite.c must produce zero rewrites; got: "
        + "; ".join(f"L{c.line}: {c.replacement}" for c in result.candidates)
    )


def test_negative_fixture_reports_every_refusal(negative):
    _, result = negative
    assert len(result.skipped) == 13


@pytest.mark.parametrize(
    ("function", "reason_fragment"),
    [
        ("param_array", "function parameter"),
        ("param_pointer", "function parameter"),
        ("heap", "pointer, not an array"),
        ("pointer_member", "pointer, not an array"),
        ("vla", "variable-length array"),
        ("returns_dest", "not a discarded-value statement"),
        ("in_condition", "not a discarded-value statement"),
        ("wide", "boundsmith only bounds byte arrays"),
        ("subscripted", "not a plain variable or member access"),
        ("incomplete", "unspecified length"),
        ("wide_cast", "boundsmith only bounds byte arrays"),
        ("cast_over_pointer", "function parameter"),
        ("unbraced_if", "not a discarded-value statement"),
    ],
)
def test_each_refusal_states_its_actual_reason(negative, function, reason_fragment):
    _, result = negative
    skips = [s for s in result.skipped if s.function == function]
    assert skips, f"expected a skip inside {function}()"
    assert any(reason_fragment in s.reason for s in skips), [s.reason for s in skips]


def test_array_parameter_is_refused_despite_libclang_reporting_an_extent(negative):
    """The subtle one: libclang reports char dst[16] as a 16-element array,
    but sizeof(dst) inside the function is the pointer size. Emitting
    sizeof(dst) there would be a wrong bound that still compiles."""
    _, result = negative
    skips = [s for s in result.skipped if s.function == "param_array"]
    assert len(skips) == 1
    assert "pointer" in skips[0].reason


def test_byte_pointer_cast_is_seen_through_but_sizeof_uses_the_operand(positive):
    """sizeof((char *)raw) would be the pointer size, so the bound must be
    spelled on the uncast operand while the cast stays in the destination."""
    _, result = positive
    cands = {c.function: c for c in result.candidates}
    assert cands["cast_dest"].replacement == (
        'snprintf((char *)raw, sizeof(raw), "%s", src)'
    )
    assert cands["cast_dest_sprintf"].replacement == (
        'snprintf((char *)raw, sizeof(raw), "%s-%d", src, id)'
    )


def test_switch_case_and_label_bodies_are_statement_positions(positive):
    """case/default/label substatements discard the value just as a braced
    block does, so refusing them would be needlessly conservative."""
    _, result = positive
    functions = [c.function for c in result.candidates]
    assert functions.count("in_switch") == 2
    assert functions.count("after_label") == 1


def test_project_local_strcpy_definition_blocks_the_rewrite():
    path = os.path.join(FIXTURES, "cstring", "own_strcpy.c")
    _, result = _analyse(path)
    assert result.candidates == []
    assert len(result.skipped) == 1
    assert "defines its own strcpy()" in result.skipped[0].reason


def test_macro_generated_call_is_not_rewritten():
    path = os.path.join(FIXTURES, "cstring", "macro_call.c")
    _, result = _analyse(path)
    assert result.candidates == []
    assert len(result.skipped) == 1
    assert "macro expansion" in result.skipped[0].reason


# -- the edits themselves -------------------------------------------------


def test_applying_all_edits_produces_compilable_text(positive, tmp_path):
    unit, result = positive
    edits = [e for c in result.candidates for e in c.edits]
    rewritten = apply_edits(unit.source, edits)
    assert b"strcpy(" not in rewritten
    assert b"sprintf(" not in rewritten or b"snprintf(" in rewritten
    out = tmp_path / "rewritten.c"
    out.write_bytes(rewritten)

    unit2 = astutil.parse(str(out), ["-std=c11"])
    assert unit2.errors() == []
    # And it is a fixed point: nothing left to rewrite.
    assert cstring.run(unit2).candidates == []


def test_check_mode_never_touches_the_file(workdir):
    path = workdir("cstring/must_rewrite.c")
    with open(path, "rb") as fh:
        before = fh.read()
    _analyse(path)
    with open(path, "rb") as fh:
        assert fh.read() == before
