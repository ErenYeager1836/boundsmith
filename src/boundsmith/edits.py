"""Byte-offset textual edits and their application.

boundsmith locates nodes through the clang AST but rewrites *text*. Working
in byte offsets (not line/column) keeps edits exact in the presence of tabs,
multi-byte UTF-8 and line continuations.
"""

from __future__ import annotations

import difflib
from dataclasses import dataclass, field


class OverlappingEditError(ValueError):
    """Raised when two edits in the same file touch overlapping byte ranges."""


@dataclass(frozen=True, order=True)
class Edit:
    """Replace ``[start, end)`` of ``path`` with ``new_text``.

    An insertion is an edit with ``start == end``.
    """

    path: str
    start: int
    end: int
    new_text: str

    def __post_init__(self) -> None:
        if self.start < 0 or self.end < self.start:
            raise ValueError(f"invalid edit range [{self.start}, {self.end}) in {self.path}")

    @property
    def is_insertion(self) -> bool:
        return self.start == self.end


@dataclass
class EditSet:
    """An ordered group of edits that must be applied atomically."""

    edits: list[Edit] = field(default_factory=list)

    def add(self, edit: Edit) -> None:
        self.edits.append(edit)

    def extend(self, edits: list[Edit]) -> None:
        self.edits.extend(edits)

    def __len__(self) -> int:
        return len(self.edits)

    def __iter__(self):
        return iter(self.edits)

    @property
    def paths(self) -> list[str]:
        seen: dict[str, None] = {}
        for e in self.edits:
            seen.setdefault(e.path, None)
        return list(seen)

    def for_path(self, path: str) -> list[Edit]:
        return [e for e in self.edits if e.path == path]


def apply_edits(data: bytes, edits: list[Edit]) -> bytes:
    """Apply ``edits`` to ``data``, rejecting overlaps.

    Edits are applied from the end of the buffer backwards so earlier offsets
    stay valid. Two edits that merely abut (``a.end == b.start``) are fine;
    genuine overlaps raise, because silently dropping one half of a rewrite is
    exactly the class of bug this tool exists to avoid.
    """
    if not edits:
        return data

    ordered = sorted(edits, key=lambda e: (e.start, e.end))
    for prev, cur in zip(ordered, ordered[1:], strict=False):
        # Insertions at the same point are allowed; real range overlap is not.
        if cur.start < prev.end:
            raise OverlappingEditError(
                f"edits overlap in {cur.path}: [{prev.start},{prev.end}) and [{cur.start},{cur.end})"
            )

    out = data
    for e in sorted(edits, key=lambda e: (e.start, e.end), reverse=True):
        if e.end > len(out):
            raise ValueError(f"edit end {e.end} past end of {e.path} ({len(out)} bytes)")
        out = out[: e.start] + e.new_text.encode("utf-8") + out[e.end :]
    return out


def unified_diff(path: str, before: bytes, after: bytes) -> str:
    """Produce a unified diff for one file, or an empty string if unchanged."""
    if before == after:
        return ""
    b = before.decode("utf-8", errors="replace").splitlines(keepends=True)
    a = after.decode("utf-8", errors="replace").splitlines(keepends=True)
    return "".join(
        difflib.unified_diff(b, a, fromfile=f"a/{path}", tofile=f"b/{path}", n=3)
    )
