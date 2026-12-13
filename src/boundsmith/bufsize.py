"""Static inference of a destination buffer's size.

This is the module the correctness of transformation 1 rests on. Every
unchecked string operation is rewritten to a bounded one that needs a size
argument; if we supply the wrong size, we have replaced a *detectable* overflow
with a *silent* one. So this module answers only "yes, exactly N bytes, and
``sizeof(expr)`` evaluates to N at that program point" or "no, and here is
why" -- it never estimates.

The non-obvious trap it exists to avoid
---------------------------------------
libclang reports a parameter declared ``char dst[16]`` as a
``ConstantArrayType`` with ``element_count == 16``, because that is what the
programmer wrote. But C adjusts array parameters to pointers, so inside the
function ``sizeof(dst)`` is the pointer size (8), not 16. Trusting the AST
element count there would emit
``snprintf(dst, sizeof(dst), "%s", src)`` with a bound of 8 on a caller-owned
buffer -- a wrong rewrite that still compiles and still passes most tests.
``PARM_DECL`` is therefore rejected outright.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

import clang.cindex as ci

from .astutil import SIMPLE_LVALUE_RE, TranslationUnit

#: Canonical type kinds whose size is exactly one byte, i.e. the element types
#: for which ``sizeof(array) == element_count``.
_BYTE_KINDS = {
    ci.TypeKind.CHAR_S,
    ci.TypeKind.CHAR_U,
    ci.TypeKind.SCHAR,
    ci.TypeKind.UCHAR,
}


#: A C-style cast to a byte pointer, e.g. ``(char*)`` or ``(const unsigned char *)``.
#: Only byte pointers are accepted, because the bound we emit is in bytes and
#: ``sizeof(array)`` is only the element count for byte element types.
_BYTE_PTR_CAST_RE = re.compile(
    r"^\(\s*(?:const\s+|volatile\s+|unsigned\s+|signed\s+)*char\s*\*\s*\)\s*(?P<rest>.+)$",
    re.DOTALL,
)


@dataclass(frozen=True)
class BufferSize:
    """A statically known destination buffer."""

    #: Source text to emit as the destination argument. This keeps any cast the
    #: original call had, so the rewritten call is typed exactly as before.
    expr: str
    #: Number of bytes, known at compile time.
    size: int
    #: The expression boundsmith will emit for the bound. ``sizeof`` is
    #: preferred over the literal so the rewrite stays correct if the
    #: declaration's extent later changes. It is spelled on the *uncast*
    #: operand, because ``sizeof((char *)buf)`` is the pointer size.
    size_expr: str
    #: How the size was established, for the report.
    origin: str


@dataclass(frozen=True)
class Unknown:
    """Why a destination buffer's size could not be established."""

    reason: str

    def __bool__(self) -> bool:
        return False


def infer(unit: TranslationUnit, arg: ci.Cursor) -> BufferSize | Unknown:
    """Infer the byte size of the buffer that ``arg`` designates.

    ``arg`` is the destination argument cursor of a call expression. Note that
    its *own* type is already array-to-pointer decayed, so the extent has to be
    recovered from the declaration it references.
    """
    text = unit.text(arg).strip()
    dest_expr = text

    # A cast to a byte pointer does not change which object is designated nor
    # its size in bytes, so it can be looked through. The cast is kept in the
    # emitted destination, but `sizeof` must be spelled on the operand --
    # `sizeof((char *)buf)` would be the pointer size.
    cast = _BYTE_PTR_CAST_RE.match(text)
    if cast:
        text = cast.group("rest").strip()

    # Strip redundant parentheses: `(buf)` is still simple.
    while text.startswith("(") and text.endswith(")") and len(text) > 2:
        text = text[1:-1].strip()

    if not SIMPLE_LVALUE_RE.match(text):
        return Unknown(
            f"destination {dest_expr!r} is not a plain variable or member access, "
            "optionally behind a byte-pointer cast, so the buffer it designates cannot "
            "be resolved statically"
        )

    decl = _referenced_decl(arg)
    if decl is None:
        return Unknown(f"destination {dest_expr!r} does not resolve to a declaration")

    if decl.kind == ci.CursorKind.PARM_DECL:
        return Unknown(
            f"destination {dest_expr!r} is a function parameter; C adjusts array parameters to "
            "pointers, so the declared extent is not the buffer's real size at this point "
            "(sizeof would yield the pointer size). Size is caller-owned and unknown here"
        )

    if decl.kind not in (ci.CursorKind.VAR_DECL, ci.CursorKind.FIELD_DECL):
        return Unknown(
            f"destination {dest_expr!r} resolves to a {decl.kind.name}, which boundsmith does "
            "not reason about"
        )

    decl_type = decl.type.get_canonical()

    if decl_type.kind == ci.TypeKind.VARIABLEARRAY:
        return Unknown(
            f"destination {dest_expr!r} is a variable-length array; its extent is a runtime "
            "value, not a compile-time constant"
        )
    if decl_type.kind == ci.TypeKind.INCOMPLETEARRAY:
        return Unknown(
            f"destination {dest_expr!r} is an array of unspecified length; the definition that "
            "fixes its extent is not visible in this translation unit"
        )
    if decl_type.kind == ci.TypeKind.POINTER:
        return Unknown(
            f"destination {dest_expr!r} is a pointer, not an array; the allocation it points at "
            "has no size recoverable from the AST"
        )
    if decl_type.kind != ci.TypeKind.CONSTANTARRAY:
        return Unknown(
            f"destination {dest_expr!r} has type {decl.type.spelling!r}, which is not a "
            "fixed-extent array"
        )

    element = decl_type.element_type.get_canonical()
    if element.kind not in _BYTE_KINDS:
        return Unknown(
            f"destination {dest_expr!r} has element type {decl_type.element_type.spelling!r}; "
            "boundsmith only bounds byte arrays, where sizeof equals the element count"
        )

    count = decl_type.element_count
    if count is None or count < 2:
        return Unknown(
            f"destination {dest_expr!r} has extent {count}; too small for a bounded string "
            "operation to be meaningful"
        )

    # `extern char buf[16];` is fine (extent is known), but a tentative
    # definition we cannot see the completion of is not reachable here because
    # the canonical type would be INCOMPLETEARRAY.
    return BufferSize(
        expr=dest_expr,
        size=count,
        size_expr=f"sizeof({text})",
        origin=(
            f"{decl.kind.name.lower().replace('_decl', '')} {decl.spelling!r} declared as "
            f"{decl.type.spelling!r} ({count} bytes)"
        ),
    )


def _referenced_decl(arg: ci.Cursor) -> ci.Cursor | None:
    """Resolve the declaration an argument expression refers to.

    Walks through the implicit casts and parenthesised expressions libclang
    reports as ``UNEXPOSED_EXPR``.
    """
    ref = arg.referenced
    if ref is not None:
        return ref

    stack = [arg]
    while stack:
        node = stack.pop()
        if (
            node.kind in (ci.CursorKind.DECL_REF_EXPR, ci.CursorKind.MEMBER_REF_EXPR)
            and node.referenced is not None
        ):
            return node.referenced
        stack.extend(node.get_children())
    return None
