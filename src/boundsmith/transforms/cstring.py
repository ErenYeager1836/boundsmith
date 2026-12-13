"""Transformation 1: unchecked C string operations to bounded equivalents.

====================  ==========================================================
Call                  Rewrite
====================  ==========================================================
``strcpy(d, s)``      ``snprintf(d, sizeof(d), "%s", s)``
``strcat(d, s)``      ``strncat(d, s, sizeof(d) - strlen(d) - 1)``
``sprintf(d, f, …)``  ``snprintf(d, sizeof(d), f, …)``
``gets(d)``           ``fgets(d, sizeof(d), stdin)``
====================  ==========================================================

Every rewrite is gated on *all* of the following. A failure of any one is
reported as a skip with its reason, never rewritten:

1. The destination's size is statically known (see :mod:`boundsmith.bufsize`).
2. The call's return value is discarded -- the replacements return something
   different (``int`` rather than ``char *``), so a used result is unsafe to
   rewrite textually.
3. The call is not inside a macro expansion.
4. The translation unit does not define its own function of that name.
5. The declaration of the replacement function is reachable, or boundsmith adds
   the include that provides it.
"""

from __future__ import annotations

import clang.cindex as ci

from .. import astutil, bufsize
from ..astutil import TranslationUnit
from ..edits import Edit
from .base import Candidate, Skipped, TransformResult

#: Functions we rewrite, and the header that declares the replacement.
_TARGETS = {
    "strcpy": "<stdio.h>",
    "strcat": "<string.h>",
    "sprintf": "<stdio.h>",
    "gets": "<stdio.h>",
}

_RULES = {
    "strcpy": "BS001",
    "strcat": "BS002",
    "sprintf": "BS003",
    "gets": "BS004",
}


def run(unit: TranslationUnit) -> TransformResult:
    result = TransformResult()
    needed_headers: set[str] = set()

    for call in unit.walk((ci.CursorKind.CALL_EXPR,)):
        name = call.spelling
        if name not in _TARGETS:
            continue
        outcome = _consider(unit, call, name)
        if isinstance(outcome, Skipped):
            result.skipped.append(outcome)
            continue
        candidate, header = outcome
        result.candidates.append(candidate)
        if header:
            needed_headers.add(header)

    # One include edit per header, attached to the first candidate that needs
    # it, so that applying any single candidate in isolation still compiles.
    if needed_headers:
        _attach_includes(unit, result, needed_headers)

    return result


#: Node kinds whose children are statement positions, where an expression's
#: value is necessarily discarded. Kept deliberately short: ``IF_STMT`` and the
#: loop statements are excluded because a call can sit in their *condition*
#: (``if (strcpy(a, b)[0])``), where the value is live, and distinguishing that
#: from an unbraced body is more subtlety than this gate needs.
_STATEMENT_PARENTS = {
    ci.CursorKind.COMPOUND_STMT,
    ci.CursorKind.DEFAULT_STMT,
    ci.CursorKind.LABEL_STMT,
}


def _same_node(a: ci.Cursor, b: ci.Cursor) -> bool:
    return a.kind == b.kind and a.extent.start.offset == b.extent.start.offset


def _value_is_discarded(call: ci.Cursor, parent: ci.Cursor | None) -> bool:
    """True when the call sits where its result is thrown away.

    The bounded replacements return ``int`` where the originals return
    ``char *``, so a live result cannot be substituted textually. Being
    conservative here costs a rewrite; being wrong changes what the program
    computes.
    """
    if parent is None:
        return False
    if parent.kind in _STATEMENT_PARENTS:
        return True
    if parent.kind == ci.CursorKind.CASE_STMT:
        # Children are [label value, substatement]. Only the substatement is a
        # statement position; the label value must be a constant expression, so
        # a call cannot legitimately appear there, but the index is checked
        # rather than assumed.
        children = list(parent.get_children())
        return len(children) >= 2 and _same_node(children[1], call)
    return False


def _consider(
    unit: TranslationUnit, call: ci.Cursor, name: str
) -> tuple[Candidate, str | None] | Skipped:
    loc = call.location
    rule = _RULES[name]
    original = unit.text(call)
    function = astutil.enclosing_function(unit, call)

    def skip(reason: str) -> Skipped:
        return Skipped(
            rule=rule,
            path=unit.path,
            line=loc.line,
            column=loc.column,
            function=function,
            original=_one_line(original),
            reason=reason,
        )

    # (3) macro expansion guard -- also proves the extent lines up with the
    # text we are about to splice, which every edit below depends on.
    if not astutil.spelled_at(unit, call, name):
        return skip(
            f"call does not appear literally as {name}(...) at its reported location, "
            "which means it came from a macro expansion; rewriting it would edit the "
            "wrong text"
        )

    # (4) the project may ship its own implementation.
    if astutil.defines_function(unit, name):
        return skip(
            f"this translation unit defines its own {name}(), so the libc bounds "
            "contract does not apply"
        )

    # (2) the return value must be discarded.
    parent = unit.parent_of(call)
    if not _value_is_discarded(call, parent):
        parent_kind = parent.kind.name if parent is not None else "<none>"
        return skip(
            f"call is not a discarded-value statement (parent is {parent_kind}); the "
            "bounded replacement returns a different type, so its result cannot be "
            "substituted textually"
        )

    args = list(call.get_arguments())
    expected = 1 if name == "gets" else 2
    if len(args) < expected:
        return skip(f"call has {len(args)} argument(s); expected at least {expected}")

    # (1) the size gate.
    size = bufsize.infer(unit, args[0])
    if not size:
        return skip(size.reason)  # type: ignore[union-attr]

    dest = size.expr
    arg_texts = [unit.text(a) for a in args]
    caveats: list[str] = []

    if name == "strcpy":
        replacement = f'snprintf({dest}, {size.size_expr}, "%s", {arg_texts[1]})'
        caveats.append(
            "an input that previously overflowed is now truncated at "
            f"{size.size - 1} bytes plus a NUL terminator, instead of corrupting memory"
        )
    elif name == "strcat":
        replacement = (
            f"strncat({dest}, {arg_texts[1]}, {size.size_expr} - strlen({dest}) - 1)"
        )
        caveats.append(
            "the bound is computed from the current contents, so the destination must "
            "already be NUL-terminated -- the same precondition strcat itself has"
        )
    elif name == "sprintf":
        rest = ", ".join(arg_texts[1:])
        replacement = f"snprintf({dest}, {size.size_expr}, {rest})"
        caveats.append(
            "snprintf returns the length the output would have had, so a caller that "
            "checks the return value for truncation sees a different value than "
            "sprintf would have returned on overflow"
        )
    else:  # gets
        replacement = f"fgets({dest}, {size.size_expr}, stdin)"
        caveats.append(
            "BEHAVIOUR CHANGE: fgets retains the trailing newline that gets() strips. "
            "Review this rewrite by hand even though it is test-verified"
        )

    header = _TARGETS[name]
    header_needed: str | None = None
    replacement_fn = replacement.split("(", 1)[0]
    if not astutil.has_include(unit, header) and not astutil.declares(unit, replacement_fn):
        header_needed = header

    extent = call.extent
    edit = Edit(
        path=unit.path,
        start=extent.start.offset,
        end=extent.end.offset,
        new_text=replacement,
    )

    candidate = Candidate(
        rule=rule,
        path=unit.path,
        line=loc.line,
        column=loc.column,
        function=function,
        original=_one_line(original),
        replacement=_one_line(replacement),
        edits=[edit],
        rationale=(
            f"{name}() performs no bounds check. Destination size is known: {size.origin}. "
            f"Bound emitted as {size.size_expr} so it tracks the declaration."
        ),
        caveats=caveats,
    )
    return candidate, header_needed


def _attach_includes(
    unit: TranslationUnit, result: TransformResult, headers: set[str]
) -> None:
    offset = astutil.include_insertion_offset(unit)
    for header in sorted(headers):
        text = f"#include {header}\n"
        for candidate in result.candidates:
            fn = candidate.replacement.split("(", 1)[0]
            if _provides(header, fn):
                candidate.edits.append(
                    Edit(path=unit.path, start=offset, end=offset, new_text=text)
                )
                candidate.rationale += f" Adds {header} for {fn}()."
                break


def _provides(header: str, fn: str) -> bool:
    return (header, fn) in {
        ("<stdio.h>", "snprintf"),
        ("<stdio.h>", "fgets"),
        ("<string.h>", "strncat"),
    }


def _one_line(text: str) -> str:
    return " ".join(text.split())
