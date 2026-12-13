"""Common vocabulary for transformations."""

from __future__ import annotations

from dataclasses import dataclass, field

from ..edits import Edit


@dataclass
class Candidate:
    """A proposed rewrite, not yet verified."""

    rule: str
    path: str
    line: int
    column: int
    function: str
    original: str
    replacement: str
    edits: list[Edit]
    rationale: str
    caveats: list[str] = field(default_factory=list)

    #: Filled in by the verification harness.
    verdict: str = "unverified"
    verdict_detail: str = ""

    @property
    def location(self) -> str:
        return f"{self.path}:{self.line}:{self.column}"

    @property
    def accepted(self) -> bool:
        return self.verdict == "accepted"


@dataclass
class Skipped:
    """A matched pattern boundsmith deliberately refused to rewrite.

    These are first-class output. A skip with a precise reason is the correct
    result when the destination size is not statically knowable, and the test
    suite pins several of them so the refusals cannot silently become rewrites.
    """

    rule: str
    path: str
    line: int
    column: int
    function: str
    original: str
    reason: str

    @property
    def location(self) -> str:
        return f"{self.path}:{self.line}:{self.column}"


@dataclass
class TransformResult:
    candidates: list[Candidate] = field(default_factory=list)
    skipped: list[Skipped] = field(default_factory=list)

    def merge(self, other: TransformResult) -> None:
        self.candidates.extend(other.candidates)
        self.skipped.extend(other.skipped)
