"""Transformation passes."""

from __future__ import annotations

from ..astutil import TranslationUnit
from . import cstring, span
from .base import Candidate, Skipped, TransformResult

#: Registry of available passes, by CLI name.
PASSES = {
    "cstring": cstring,
    "span": span,
}

DEFAULT_PASSES = ("cstring", "span")

__all__ = [
    "PASSES",
    "DEFAULT_PASSES",
    "Candidate",
    "Skipped",
    "TransformResult",
    "run_passes",
]


def run_passes(unit: TranslationUnit, names) -> TransformResult:
    result = TransformResult()
    for name in names:
        module = PASSES[name]
        if name == "span" and not unit.is_cxx:
            continue
        result.merge(module.run(unit))
    return result
