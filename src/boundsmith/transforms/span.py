"""Transformation 2: ``(T* ptr, size_t len)`` parameter pairs to ``std::span<T>``.

::

    static int sum(const int *p, size_t n) {     static int sum(std::span<const int> p) {
      int t = 0;                                   int t = 0;
      for (size_t i = 0; i < n; ++i)        ->     for (size_t i = 0; i < p.size(); ++i)
        t += p[i];                                   t += p[i];
      return t;                                    return t;
    }                                            }

    sum(values, 4);                              sum(std::span<const int>(values, 4));

Prior art, stated plainly
-------------------------
clang's own ``-Wunsafe-buffer-usage -fsafe-buffer-usage-suggestions`` already
emits the parameter type change here, and it does so with full Sema
information that this pass does not have. What it does *not* do is remove the
now-redundant length parameter or update call sites, so its fix-it alone does
not compile. That gap -- dropping the length parameter, rewriting its uses to
``.size()``, and fixing every call site -- is the only thing this pass adds.
If you want the parameter retyped and nothing else, prefer clang's fix-it.

Scope
-----
Deliberately narrow, because a wrong rewrite here changes a function's ABI:

* **internal linkage only** (``static``, or in an anonymous namespace). A
  non-static function can be called from a translation unit boundsmith is not
  looking at, and this pass has no whole-program view, so it would silently
  break those callers.
* the pointer parameter is used *only* as the base of a subscript;
* the length parameter is used *only* inside comparisons;
* free functions with a body, not variadic, not templates, not methods.

Anything else is reported as a skip.
"""

from __future__ import annotations

import clang.cindex as ci

from .. import astutil
from ..astutil import TranslationUnit
from ..edits import Edit
from .base import Candidate, Skipped, TransformResult

RULE = "BS010"

_INTEGER_KINDS = {
    ci.TypeKind.INT,
    ci.TypeKind.UINT,
    ci.TypeKind.LONG,
    ci.TypeKind.ULONG,
    ci.TypeKind.LONGLONG,
    ci.TypeKind.ULONGLONG,
    ci.TypeKind.SHORT,
    ci.TypeKind.USHORT,
}

_SKIP_POINTEE_KINDS = {
    ci.TypeKind.VOID,
    ci.TypeKind.FUNCTIONPROTO,
    ci.TypeKind.FUNCTIONNOPROTO,
    ci.TypeKind.UNEXPOSED,
}


def run(unit: TranslationUnit) -> TransformResult:
    result = TransformResult()
    if not unit.is_cxx:
        return result

    for fn in unit.walk((ci.CursorKind.FUNCTION_DECL,)):
        if not fn.is_definition():
            continue
        params = [c for c in fn.get_children() if c.kind == ci.CursorKind.PARM_DECL]
        pair = _find_pair(params)
        if pair is None:
            continue
        idx, ptr, length = pair

        outcome = _consider(unit, fn, idx, ptr, length, params)
        if isinstance(outcome, Skipped):
            result.skipped.append(outcome)
        elif outcome is not None:
            result.candidates.append(outcome)

    return result


def _find_pair(params: list[ci.Cursor]) -> tuple[int, ci.Cursor, ci.Cursor] | None:
    """First adjacent (pointer, integer) parameter pair, if any."""
    for i in range(len(params) - 1):
        ptr, length = params[i], params[i + 1]
        ptype = ptr.type.get_canonical()
        ltype = length.type.get_canonical()
        if ptype.kind != ci.TypeKind.POINTER:
            continue
        if ptype.get_pointee().get_canonical().kind in _SKIP_POINTEE_KINDS:
            continue
        if ltype.kind not in _INTEGER_KINDS:
            continue
        return i, ptr, length
    return None


def _consider(
    unit: TranslationUnit,
    fn: ci.Cursor,
    idx: int,
    ptr: ci.Cursor,
    length: ci.Cursor,
    params: list[ci.Cursor],
) -> Candidate | Skipped | None:
    loc = fn.location
    signature = _signature_text(unit, fn)

    def skip(reason: str) -> Skipped:
        return Skipped(
            rule=RULE,
            path=unit.path,
            line=loc.line,
            column=loc.column,
            function=fn.spelling,
            original=signature,
            reason=reason,
        )

    if fn.type.is_function_variadic():
        return skip(f"{fn.spelling}() is variadic; boundsmith does not rewrite its signature")

    if _has_internal_linkage(fn) is False:
        return skip(
            f"{fn.spelling}() does not have internal linkage, so it may be called from a "
            "translation unit boundsmith cannot see. Changing its signature without a "
            "whole-program view would break those callers silently"
        )

    body = _body_of(fn)
    if body is None:
        return skip(f"{fn.spelling}() has no visible compound body")

    pointee = ptr.type.get_canonical().get_pointee()
    elem = _element_type_text(unit, ptr)
    if elem is None:
        return skip(
            f"could not recover a spellable element type for parameter "
            f"{ptr.spelling!r} (type {ptr.type.spelling!r})"
        )

    # -- how is the pointer used? -------------------------------------------
    ptr_uses = _uses_of(unit, body, ptr)
    if not ptr_uses:
        return skip(f"parameter {ptr.spelling!r} is unused; nothing to bound")
    for use in ptr_uses:
        node, parent = _effective_parent(unit, use)
        if parent is None or parent.kind != ci.CursorKind.ARRAY_SUBSCRIPT_EXPR:
            kind = parent.kind.name if parent is not None else "<none>"
            return skip(
                f"parameter {ptr.spelling!r} is used at line {use.location.line} in a "
                f"{kind} rather than as a subscript base. boundsmith only rewrites "
                "pointers whose every use is p[i], because any other use (assignment, "
                "address-of, being passed on, arithmetic) can let the pointer escape "
                "its bounds"
            )
        subscript_children = list(parent.get_children())
        if not subscript_children or subscript_children[0] != node:
            return skip(
                f"parameter {ptr.spelling!r} is used at line {use.location.line} as a "
                "subscript index rather than the subscript base"
            )

    # -- how is the length used? --------------------------------------------
    len_uses = _uses_of(unit, body, length)
    if not len_uses:
        return skip(
            f"parameter {length.spelling!r} is unused, so it is not demonstrably this "
            "buffer's length"
        )
    for use in len_uses:
        _, parent = _effective_parent(unit, use)
        if parent is None or not _is_comparison(unit, parent):
            kind = parent.kind.name if parent is not None else "<none>"
            return skip(
                f"parameter {length.spelling!r} is used at line {use.location.line} in a "
                f"{kind} that is not a comparison. boundsmith requires the length to be "
                "used only for bounds, otherwise it may carry meaning beyond the extent "
                "and .size() is not a faithful substitute"
            )

    # -- call sites ----------------------------------------------------------
    call_sites = _call_sites(unit, fn)
    span_type = f"std::span<{elem}>"

    edits: list[Edit] = []

    # Parameter list: collapse the two parameters into one span parameter.
    start = ptr.extent.start.offset
    end = length.extent.end.offset
    edits.append(Edit(unit.path, start, end, f"{span_type} {ptr.spelling}"))

    # Length uses become .size().
    for use in len_uses:
        e = use.extent
        edits.append(Edit(unit.path, e.start.offset, e.end.offset, f"{ptr.spelling}.size()"))

    # Call sites: wrap the argument pair in a span.
    for call in call_sites:
        args = list(call.get_arguments())
        if len(args) != len(params):
            return skip(
                f"a call to {fn.spelling}() at line {call.location.line} passes "
                f"{len(args)} argument(s) for {len(params)} parameter(s); boundsmith "
                "will not guess the mapping"
            )
        if not astutil.spelled_at(unit, call, fn.spelling):
            return skip(
                f"a call to {fn.spelling}() at line {call.location.line} comes from a "
                "macro expansion, so its arguments cannot be rewritten textually"
            )
        a_ptr, a_len = args[idx], args[idx + 1]
        edits.append(
            Edit(
                unit.path,
                a_ptr.extent.start.offset,
                a_len.extent.end.offset,
                f"{span_type}({unit.text(a_ptr)}, {unit.text(a_len)})",
            )
        )

    if not astutil.has_include(unit, "<span>"):
        offset = astutil.include_insertion_offset(unit)
        edits.append(Edit(unit.path, offset, offset, "#include <span>\n"))

    caveats = [
        f"{len(call_sites)} call site(s) in this translation unit were updated; the "
        "pass only runs on internal-linkage functions, so there are no callers "
        "elsewhere to update",
        "comparisons against the length now compare against an unsigned "
        "std::size_t; a signed loop counter may provoke a sign-compare warning",
    ]
    if pointee.is_const_qualified():
        caveats.append("element type is const-qualified, so the span is read-only")

    return Candidate(
        rule=RULE,
        path=unit.path,
        line=loc.line,
        column=loc.column,
        function=fn.spelling,
        original=signature,
        replacement=_proposed_signature(unit, fn, ptr, length, span_type),
        edits=edits,
        rationale=(
            f"{ptr.spelling!r} and {length.spelling!r} are an adjacent pointer/length "
            f"pair: {ptr.spelling!r} is only ever subscripted and {length.spelling!r} is "
            "only ever compared, so the length is this buffer's extent and nothing else. "
            f"{span_type} carries both in the type system. clang's own fix-it retypes the "
            "parameter but leaves the length parameter and the call sites; this also "
            "removes the parameter and updates both."
        ),
        caveats=caveats,
    )


def _has_internal_linkage(fn: ci.Cursor) -> bool:
    try:
        return fn.linkage in (ci.LinkageKind.INTERNAL, ci.LinkageKind.UNIQUE_EXTERNAL)
    except Exception:  # pragma: no cover - binding differences
        return False


def _body_of(fn: ci.Cursor) -> ci.Cursor | None:
    for child in fn.get_children():
        if child.kind == ci.CursorKind.COMPOUND_STMT:
            return child
    return None


def _uses_of(unit: TranslationUnit, body: ci.Cursor, param: ci.Cursor) -> list[ci.Cursor]:
    """Every DeclRefExpr in ``body`` that refers to ``param``."""
    found: list[ci.Cursor] = []
    stack = [body]
    target = param.get_usr()
    while stack:
        node = stack.pop()
        if node.kind == ci.CursorKind.DECL_REF_EXPR:
            ref = node.referenced
            if ref is not None and ref.get_usr() == target:
                found.append(node)
        stack.extend(node.get_children())
    return found


#: Node kinds libclang interposes between an expression and its real syntactic
#: parent: implicit lvalue-to-rvalue and array-to-pointer casts surface as
#: UNEXPOSED_EXPR, and redundant parentheses as PAREN_EXPR. Neither changes
#: what is being done to the value, so both are transparent for use analysis.
_TRANSPARENT = {
    ci.CursorKind.UNEXPOSED_EXPR,
    ci.CursorKind.PAREN_EXPR,
}


def _effective_parent(
    unit: TranslationUnit, use: ci.Cursor
) -> tuple[ci.Cursor, ci.Cursor | None]:
    """Walk up past transparent wrappers.

    Returns ``(outermost_wrapper, its_parent)`` so a caller can both classify
    the parent and check which operand position the use occupies.
    """
    node = use
    parent = unit.parent_of(node)
    while parent is not None and parent.kind in _TRANSPARENT:
        node = parent
        parent = unit.parent_of(node)
    return node, parent


def _is_comparison(unit: TranslationUnit, cursor: ci.Cursor) -> bool:
    if cursor.kind != ci.CursorKind.BINARY_OPERATOR:
        return False
    children = list(cursor.get_children())
    if len(children) != 2:
        return False
    # The operator token sits between the two operands.
    gap_start = children[0].extent.end.offset
    gap_end = children[1].extent.start.offset
    gap = unit.source[gap_start:gap_end].decode("utf-8", errors="replace")
    return any(op in gap for op in ("<", ">", "<=", ">=", "==", "!="))


def _call_sites(unit: TranslationUnit, fn: ci.Cursor) -> list[ci.Cursor]:
    target = fn.get_usr()
    out: list[ci.Cursor] = []
    for call in unit.walk((ci.CursorKind.CALL_EXPR,)):
        ref = call.referenced
        if ref is not None and ref.get_usr() == target:
            out.append(call)
    return out


def _element_type_text(unit: TranslationUnit, ptr: ci.Cursor) -> str | None:
    """Spell the span's element type, preserving const."""
    spelling = ptr.type.spelling  # e.g. "const int *"
    if "*" not in spelling:
        return None
    elem = spelling.rsplit("*", 1)[0].strip()
    if not elem or "(" in elem or "[" in elem:
        return None
    return elem


def _signature_text(unit: TranslationUnit, fn: ci.Cursor) -> str:
    text = unit.text(fn)
    head = text.split("{", 1)[0].strip()
    return " ".join(head.split())


def _proposed_signature(
    unit: TranslationUnit,
    fn: ci.Cursor,
    ptr: ci.Cursor,
    length: ci.Cursor,
    span_type: str,
) -> str:
    original = _signature_text(unit, fn)
    old = unit.source[ptr.extent.start.offset : length.extent.end.offset].decode(
        "utf-8", errors="replace"
    )
    return " ".join(original.replace(" ".join(old.split()), f"{span_type} {ptr.spelling}").split())
