"""Human- and machine-readable reporting."""

from __future__ import annotations

import json
from dataclasses import dataclass, field

from .transforms.base import Candidate, Skipped

RESET = "\033[0m"
BOLD = "\033[1m"
RED = "\033[31m"
GREEN = "\033[32m"
YELLOW = "\033[33m"
DIM = "\033[2m"


@dataclass
class Report:
    candidates: list[Candidate] = field(default_factory=list)
    skipped: list[Skipped] = field(default_factory=list)
    baseline: str = ""
    verification_level: str = "compile"
    notes: list[str] = field(default_factory=list)

    @property
    def accepted(self) -> list[Candidate]:
        return [c for c in self.candidates if c.verdict == "accepted"]

    @property
    def rejected(self) -> list[Candidate]:
        return [c for c in self.candidates if c.verdict == "rejected"]

    @property
    def unverified(self) -> list[Candidate]:
        return [c for c in self.candidates if c.verdict == "unverified"]


def _c(text: str, colour: str, use_colour: bool) -> str:
    return f"{colour}{text}{RESET}" if use_colour else text


def render_text(report: Report, *, colour: bool = True, verbose: bool = False) -> str:
    out: list[str] = []
    add = out.append

    add(_c("boundsmith", BOLD, colour))
    add(f"  verification: {report.verification_level}")
    if report.baseline:
        add(f"  baseline:     {report.baseline}")
    add("")

    if report.accepted:
        add(_c(f"VERIFIED ({len(report.accepted)})", GREEN + BOLD, colour))
        for cand in report.accepted:
            add(f"  {cand.location}  [{cand.rule}]  in {cand.function}()")
            add(f"    - {cand.original}")
            add(f"    + {cand.replacement}")
            add(_c(f"    why:    {cand.rationale}", DIM, colour))
            add(_c(f"    gates:  {cand.verdict_detail}", DIM, colour))
            for caveat in cand.caveats:
                add(_c(f"    note:   {caveat}", YELLOW, colour))
            add("")

    if report.rejected:
        add(_c(f"REJECTED BY VERIFICATION ({len(report.rejected)})", RED + BOLD, colour))
        for cand in report.rejected:
            add(f"  {cand.location}  [{cand.rule}]  in {cand.function}()")
            add(f"    proposed: {cand.replacement}")
            add(_c(f"    rejected: {cand.verdict_detail}", RED, colour))
            add("")

    if report.unverified:
        add(_c(f"UNVERIFIED ({len(report.unverified)})", YELLOW + BOLD, colour))
        for cand in report.unverified:
            add(f"  {cand.location}  [{cand.rule}]  {cand.replacement}")
        add("")

    if report.skipped:
        header = f"SKIPPED -- NOT REWRITTEN ({len(report.skipped)})"
        add(_c(header, YELLOW + BOLD, colour))
        if not verbose:
            add(_c("  (these are refusals, not failures; -v for full reasons)", DIM, colour))
        for skip in report.skipped:
            add(f"  {skip.location}  [{skip.rule}]  {skip.original}")
            reason = skip.reason if verbose else _truncate(skip.reason, 100)
            add(_c(f"    reason: {reason}", DIM, colour))
        add("")

    total = len(report.candidates)
    add(_c("summary", BOLD, colour))
    add(
        f"  {total} candidate(s): {len(report.accepted)} verified, "
        f"{len(report.rejected)} rejected, {len(report.unverified)} unverified; "
        f"{len(report.skipped)} pattern(s) skipped"
    )
    for note in report.notes:
        add(_c(f"  note: {note}", YELLOW, colour))
    return "\n".join(out)


def render_json(report: Report) -> str:
    payload = {
        "verification_level": report.verification_level,
        "baseline": report.baseline,
        "notes": report.notes,
        "candidates": [
            {
                "rule": c.rule,
                "path": c.path,
                "line": c.line,
                "column": c.column,
                "function": c.function,
                "original": c.original,
                "replacement": c.replacement,
                "rationale": c.rationale,
                "caveats": c.caveats,
                "verdict": c.verdict,
                "verdict_detail": c.verdict_detail,
            }
            for c in report.candidates
        ],
        "skipped": [
            {
                "rule": s.rule,
                "path": s.path,
                "line": s.line,
                "column": s.column,
                "function": s.function,
                "original": s.original,
                "reason": s.reason,
            }
            for s in report.skipped
        ],
        "summary": {
            "candidates": len(report.candidates),
            "verified": len(report.accepted),
            "rejected": len(report.rejected),
            "unverified": len(report.unverified),
            "skipped": len(report.skipped),
        },
    }
    return json.dumps(payload, indent=2)


def _truncate(text: str, width: int) -> str:
    return text if len(text) <= width else text[: width - 3] + "..."
