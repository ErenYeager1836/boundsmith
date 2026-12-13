"""Thin helpers over the libclang Python bindings.

Only what boundsmith actually needs: parse a translation unit, know each
node's parent, read the exact source text behind a node, and decide whether a
node came from a macro expansion (in which case we must not rewrite it).
"""

from __future__ import annotations

import os
import re
import subprocess
from dataclasses import dataclass, field

import clang.cindex as ci

_IDENT = r"[A-Za-z_][A-Za-z0-9_]*"

#: A destination expression we are willing to reason about: a bare identifier
#: or a chain of member accesses. Deliberately excludes subscripts, casts,
#: calls and pointer arithmetic -- for those we cannot cheaply prove what
#: ``sizeof`` would yield, so we skip instead of guessing.
SIMPLE_LVALUE_RE = re.compile(rf"^{_IDENT}(?:\s*(?:\.|->)\s*{_IDENT})*$")


class ParseError(RuntimeError):
    """The translation unit could not be parsed at all."""


def _configure_libclang() -> None:
    """Point the bindings at a usable libclang, if they are not already."""
    if getattr(_configure_libclang, "_done", False):
        return
    override = os.environ.get("BOUNDSMITH_LIBCLANG")
    if override:
        if os.path.isdir(override):
            ci.Config.set_library_path(override)
        else:
            ci.Config.set_library_file(override)
    _configure_libclang._done = True  # type: ignore[attr-defined]


def builtin_include_args() -> list[str]:
    """``-I`` flags for clang's own builtin headers (``stddef.h`` and friends).

    libclang does not infer its resource directory the way the ``clang``
    driver does, so without this a system header that pulls in ``stddef.h``
    fails to resolve. That degrades every type query downstream -- a
    destination array can come back as an error type and be skipped for the
    wrong reason -- so it is worth probing for once per process.
    """
    cached = getattr(builtin_include_args, "_cached", None)
    if cached is not None:
        return list(cached)

    args: list[str] = []
    for exe in ("clang", "clang++"):
        try:
            out = subprocess.run(
                [exe, "-print-resource-dir"],
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            continue
        resource_dir = out.stdout.strip()
        if out.returncode == 0 and resource_dir:
            include = os.path.join(resource_dir, "include")
            if os.path.isdir(include):
                args = ["-isystem", include]
            break

    builtin_include_args._cached = args  # type: ignore[attr-defined]
    return list(args)


@dataclass
class TranslationUnit:
    """A parsed translation unit plus the bytes it was parsed from."""

    path: str
    tu: ci.TranslationUnit
    source: bytes
    args: list[str]
    parents: dict[int, ci.Cursor] = field(default_factory=dict)

    @property
    def cursor(self) -> ci.Cursor:
        return self.tu.cursor

    @property
    def is_cxx(self) -> bool:
        return is_cxx_path(self.path) or any(
            a.startswith(("-std=c++", "-std=gnu++", "-xc++", "-x c++")) for a in self.args
        )

    def errors(self) -> list[str]:
        return [
            f"{d.location.file}:{d.location.line}:{d.location.column}: {d.spelling}"
            for d in self.tu.diagnostics
            if d.severity >= ci.Diagnostic.Error
        ]

    def text(self, cursor: ci.Cursor) -> str:
        """Exact source text behind ``cursor``."""
        e = cursor.extent
        return self.source[e.start.offset : e.end.offset].decode("utf-8", errors="replace")

    def parent_of(self, cursor: ci.Cursor) -> ci.Cursor | None:
        return self.parents.get(_key(cursor))

    def in_main_file(self, cursor: ci.Cursor) -> bool:
        f = cursor.location.file
        return f is not None and os.path.realpath(f.name) == os.path.realpath(self.path)

    def walk(self, kinds: tuple[ci.CursorKind, ...] | None = None):
        """Yield every cursor physically located in the file we are rewriting."""
        for cur in _descend(self.cursor):
            if kinds is not None and cur.kind not in kinds:
                continue
            if not self.in_main_file(cur):
                continue
            yield cur


def _key(cursor: ci.Cursor) -> int:
    e = cursor.extent
    return hash((cursor.hash, e.start.offset, e.end.offset, cursor.kind))


def _descend(cursor: ci.Cursor):
    for child in cursor.get_children():
        yield child
        yield from _descend(child)


def is_cxx_path(path: str) -> bool:
    return os.path.splitext(path)[1].lower() in {
        ".cc",
        ".cpp",
        ".cxx",
        ".c++",
        ".hpp",
        ".hh",
        ".hxx",
        ".ipp",
    }


def parse(path: str, args: list[str] | None = None) -> TranslationUnit:
    """Parse ``path`` and build the parent map in one pass."""
    _configure_libclang()
    args = list(args or [])
    if not any(a.startswith(("-std=", "-x")) for a in args):
        args.append("-std=c++20" if is_cxx_path(path) else "-std=c11")
    args.extend(builtin_include_args())

    index = ci.Index.create()
    try:
        tu = index.parse(
            path,
            args=args,
            options=ci.TranslationUnit.PARSE_DETAILED_PROCESSING_RECORD,
        )
    except ci.TranslationUnitLoadError as exc:  # pragma: no cover - environment dependent
        raise ParseError(f"libclang could not parse {path}: {exc}") from exc

    with open(path, "rb") as fh:
        source = fh.read()

    unit = TranslationUnit(path=path, tu=tu, source=source, args=args)
    stack = [tu.cursor]
    while stack:
        node = stack.pop()
        for child in node.get_children():
            unit.parents[_key(child)] = node
            stack.append(child)
    return unit


def spelled_at(unit: TranslationUnit, cursor: ci.Cursor, name: str) -> bool:
    """True when the source text at ``cursor`` really starts with ``name``.

    A node synthesised inside a macro body has an extent that does not line up
    with its spelling, so this doubles as a macro-expansion guard: if the text
    we are about to rewrite does not literally begin with the callee name, we
    do not understand the node well enough to touch it.
    """
    text = unit.text(cursor)
    stripped = text.lstrip()
    if not stripped.startswith(name):
        return False
    rest = stripped[len(name) :].lstrip()
    return rest.startswith("(")


def from_macro(cursor: ci.Cursor) -> bool:
    """True when the node's location sits inside a macro expansion."""
    try:
        return bool(cursor.location.is_in_system_header) is False and bool(
            ci.conf.lib.clang_Location_isFromMainFile(cursor.location) == 0
        )
    except Exception:  # pragma: no cover - binding differences
        return False


def enclosing_function(unit: TranslationUnit, cursor: ci.Cursor) -> str:
    """Name of the function a cursor sits in, or ``"<file scope>"``."""
    node: ci.Cursor | None = cursor
    fn_kinds = {
        ci.CursorKind.FUNCTION_DECL,
        ci.CursorKind.CXX_METHOD,
        ci.CursorKind.CONSTRUCTOR,
        ci.CursorKind.DESTRUCTOR,
        ci.CursorKind.FUNCTION_TEMPLATE,
    }
    while node is not None:
        if node.kind in fn_kinds:
            return node.spelling
        node = unit.parent_of(node)
    return "<file scope>"


def defines_function(unit: TranslationUnit, name: str) -> bool:
    """True when this TU contains its *own* definition of ``name``.

    Projects that ship a private ``strcpy`` must not have their calls rewritten
    to the libc contract, so this is a hard precondition check.
    """
    for cur in _descend(unit.cursor):
        if cur.kind != ci.CursorKind.FUNCTION_DECL:
            continue
        if cur.spelling != name:
            continue
        if cur.is_definition():
            return True
    return False


def declares(unit: TranslationUnit, name: str) -> bool:
    """True when ``name`` is declared anywhere visible in the TU."""
    for cur in _descend(unit.cursor):
        if cur.kind == ci.CursorKind.FUNCTION_DECL and cur.spelling == name:
            return True
    return False


def include_insertion_offset(unit: TranslationUnit) -> int:
    """Byte offset just after the last ``#include`` at the top of the file.

    Falls back to offset 0 when the file has no includes.
    """
    last_end = 0
    for match in re.finditer(rb"^[ \t]*#[ \t]*include[^\n]*\n", unit.source, re.MULTILINE):
        last_end = match.end()
    return last_end


def has_include(unit: TranslationUnit, header: str) -> bool:
    """True when the file textually includes ``header`` (e.g. ``<stdio.h>``)."""
    inner = header.strip("<>\"")
    pattern = rb"^[ \t]*#[ \t]*include[ \t]*[<\"]" + re.escape(inner.encode()) + rb"[>\"]"
    return re.search(pattern, unit.source, re.MULTILINE) is not None
