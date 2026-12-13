"""Tests for the byte-offset edit model."""

from __future__ import annotations

import pytest

from boundsmith.edits import Edit, EditSet, OverlappingEditError, apply_edits, unified_diff


def test_single_replacement():
    assert apply_edits(b"abcdef", [Edit("f", 2, 4, "XY")]) == b"abXYef"


def test_insertion_is_a_zero_width_edit():
    assert apply_edits(b"abcdef", [Edit("f", 3, 3, "--")]) == b"abc--def"


def test_multiple_edits_do_not_shift_each_other():
    """Applied back-to-front, so an early edit cannot invalidate a later one."""
    edits = [Edit("f", 0, 1, "LONGER"), Edit("f", 4, 5, "Z")]
    assert apply_edits(b"abcde", edits) == b"LONGERbcdZ"


def test_abutting_edits_are_allowed():
    edits = [Edit("f", 0, 2, "X"), Edit("f", 2, 4, "Y")]
    assert apply_edits(b"abcd", edits) == b"XY"


def test_overlapping_edits_raise_rather_than_silently_dropping_one():
    with pytest.raises(OverlappingEditError):
        apply_edits(b"abcdef", [Edit("f", 1, 4, "X"), Edit("f", 3, 5, "Y")])


def test_identical_ranges_are_an_overlap():
    with pytest.raises(OverlappingEditError):
        apply_edits(b"abcdef", [Edit("f", 1, 3, "X"), Edit("f", 1, 3, "Y")])


def test_edit_past_end_of_file_raises():
    with pytest.raises(ValueError, match="past end"):
        apply_edits(b"abc", [Edit("f", 1, 99, "X")])


def test_negative_or_inverted_range_is_rejected_at_construction():
    with pytest.raises(ValueError):
        Edit("f", 5, 2, "X")
    with pytest.raises(ValueError):
        Edit("f", -1, 2, "X")


def test_empty_edit_list_is_a_no_op():
    assert apply_edits(b"abc", []) == b"abc"


def test_multibyte_source_offsets_are_byte_offsets():
    """Offsets come from libclang, which counts bytes, not code points."""
    data = "héllo".encode()  # 6 bytes, 5 characters
    assert len(data) == 6
    assert apply_edits(data, [Edit("f", 3, 6, "XYZ")]) == "héXYZ".encode()


def test_unified_diff_is_empty_when_nothing_changed():
    assert unified_diff("f.c", b"same\n", b"same\n") == ""


def test_unified_diff_labels_both_sides():
    out = unified_diff("f.c", b"old\n", b"new\n")
    assert "--- a/f.c" in out
    assert "+++ b/f.c" in out
    assert "-old" in out
    assert "+new" in out


def test_editset_tracks_paths_in_insertion_order():
    es = EditSet()
    es.add(Edit("b.c", 0, 1, "x"))
    es.add(Edit("a.c", 0, 1, "y"))
    es.add(Edit("b.c", 2, 3, "z"))
    assert es.paths == ["b.c", "a.c"]
    assert len(es.for_path("b.c")) == 2
    assert len(es) == 3
