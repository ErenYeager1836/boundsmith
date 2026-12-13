"""Command-line interface.

Three modes, and the default is the safe one:

``--check``   analyse and report; change nothing (default)
``--diff``    emit a unified diff of the *verified* rewrites to stdout
``--apply``   write the verified rewrites to disk

Files are never modified without ``--apply``.
"""

from __future__ import annotations

import argparse
import os
import sys

from . import __version__, astutil
from .astutil import ParseError
from .compiledb import CompilationDatabase
from .edits import Edit, apply_edits, unified_diff
from .report import Report, render_json, render_text
from .transforms import DEFAULT_PASSES, PASSES, run_passes
from .verify import LEVEL_COMPILE, LEVEL_FULL, LEVEL_NONE, LEVELS, VerificationUnavailable, Verifier

_SOURCE_EXTS = {".c", ".cc", ".cpp", ".cxx", ".c++"}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="boundsmith",
        description=(
            "Retrofit memory safety into C/C++ by rewriting source, verifying every "
            "transformation before emitting it."
        ),
        epilog=(
            "Verification is evidence, not proof: passing the compile and test gates "
            "shows a rewrite is well-typed and does not regress observed behaviour, not "
            "that it is semantically equivalent."
        ),
    )
    parser.add_argument("paths", nargs="+", help="source files or directories to analyse")

    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--check",
        action="store_true",
        help="report only, change nothing (default)",
    )
    mode.add_argument(
        "--diff",
        action="store_true",
        help="print a unified diff of the verified rewrites",
    )
    mode.add_argument(
        "--apply",
        action="store_true",
        help="write the verified rewrites to disk",
    )

    parser.add_argument(
        "--passes",
        default=",".join(DEFAULT_PASSES),
        help=f"comma-separated transformation passes ({', '.join(PASSES)}); default: %(default)s",
    )
    parser.add_argument(
        "--verify",
        choices=LEVELS,
        default=LEVEL_COMPILE,
        help=(
            "verification depth: none (unsafe, reports as unverified), "
            "compile (re-typecheck the TU), full (compile + build + test); "
            "default: %(default)s"
        ),
    )
    parser.add_argument("--project-root", help="root the harness copies; default: common ancestor")
    parser.add_argument("--build-cmd", help="build command, run in the workspace root (--verify full)")
    parser.add_argument("--test-cmd", help="test command, run in the workspace root (--verify full)")
    parser.add_argument(
        "--compile-commands",
        help="path to compile_commands.json; autodetected when omitted",
    )
    parser.add_argument(
        "--cflags",
        default="",
        help="extra flags for parsing and for the fallback compile gate",
    )
    parser.add_argument("--timeout", type=int, default=900, help="per-gate timeout in seconds")
    parser.add_argument("--json", action="store_true", help="machine-readable report on stdout")
    parser.add_argument("-v", "--verbose", action="store_true", help="full skip reasons")
    parser.add_argument("--no-colour", action="store_true", help="disable ANSI colour")
    parser.add_argument("--version", action="version", version=f"boundsmith {__version__}")
    return parser


def collect_sources(paths: list[str]) -> list[str]:
    out: list[str] = []
    for path in paths:
        if os.path.isfile(path):
            out.append(os.path.realpath(path))
        elif os.path.isdir(path):
            for root, dirs, files in os.walk(path):
                dirs[:] = [
                    d for d in dirs if d not in {".git", "build", "node_modules", "__pycache__"}
                ]
                for name in sorted(files):
                    if os.path.splitext(name)[1].lower() in _SOURCE_EXTS:
                        out.append(os.path.realpath(os.path.join(root, name)))
    seen: dict[str, None] = {}
    for path in out:
        seen.setdefault(path, None)
    return list(seen)


def _project_root(explicit: str | None, sources: list[str]) -> str:
    if explicit:
        return os.path.realpath(explicit)
    if len(sources) == 1:
        return os.path.dirname(sources[0])
    return os.path.commonpath([os.path.dirname(s) for s in sources])


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    colour = not args.no_colour and sys.stdout.isatty()

    try:
        passes = _resolve_passes(args.passes)
    except KeyError as exc:
        print(f"boundsmith: unknown pass {exc.args[0]!r}", file=sys.stderr)
        return 2

    sources = collect_sources(args.paths)
    if not sources:
        print("boundsmith: no C/C++ sources found in the given paths", file=sys.stderr)
        return 2

    root = _project_root(args.project_root, sources)
    extra_cflags = args.cflags.split() if args.cflags else []

    compile_db: CompilationDatabase | None = None
    if args.compile_commands:
        compile_db = CompilationDatabase.load(args.compile_commands)
    else:
        compile_db = CompilationDatabase.find(root)

    report = Report(verification_level=args.verify)
    if compile_db is not None and compile_db.path:
        report.notes.append(
            f"using project flags from {os.path.relpath(compile_db.path, root)} "
            f"({len(compile_db)} translation units)"
        )
    elif args.verify != LEVEL_NONE:
        report.notes.append(
            "no compile_commands.json found; the compile gate uses inferred flags, which "
            "is weaker than the project's real ones"
        )

    if args.verify == LEVEL_FULL and not args.test_cmd:
        report.notes.append(
            "--verify full without --test-cmd: only the compile and build gates run, so "
            "no behavioural evidence is collected"
        )

    # ---- analyse ---------------------------------------------------------
    analysed: list[str] = []
    for source in sources:
        entry = compile_db.lookup(source) if compile_db else None
        parse_args = entry.parse_args() if entry else []
        parse_args.extend(extra_cflags)
        try:
            unit = astutil.parse(source, parse_args)
        except ParseError as exc:
            report.notes.append(str(exc))
            continue
        errors = unit.errors()
        if errors:
            report.notes.append(
                f"{os.path.relpath(source, root)}: parsed with "
                f"{len(errors)} error diagnostic(s); analysis of this file may be "
                f"incomplete (first: {errors[0]})"
            )
        result = run_passes(unit, passes)
        report.candidates.extend(result.candidates)
        report.skipped.extend(result.skipped)
        analysed.append(source)

    # ---- verify ----------------------------------------------------------
    verifier: Verifier | None = None
    try:
        with Verifier(
            root,
            level=args.verify,
            compile_db=compile_db,
            build_cmd=args.build_cmd,
            test_cmd=args.test_cmd,
            extra_cflags=extra_cflags,
            timeout=args.timeout,
        ) as verifier:
            if args.verify == LEVEL_NONE:
                report.baseline = "verification disabled (--verify none)"
                for candidate in report.candidates:
                    candidate.verdict = "unverified"
                    candidate.verdict_detail = "no gates were run"
            else:
                touched = sorted({c.path for c in report.candidates}) or analysed[:1]
                baseline = verifier.run_baseline(touched)
                report.baseline = baseline.detail
                verifier.verify_candidates(report.candidates)
    except VerificationUnavailable as exc:
        report.baseline = f"unavailable -- {exc}"
        report.notes.append(
            "no candidate was emitted because the baseline could not be established; "
            "fix the project's build or test command, or use --verify none to see "
            "unverified proposals"
        )
        for candidate in report.candidates:
            candidate.verdict = "unverified"
            candidate.verdict_detail = "baseline unavailable"

    # ---- output ----------------------------------------------------------
    emitted = [c for c in report.candidates if c.verdict in ("accepted", "unverified")]
    emit_unverified = args.verify == LEVEL_NONE
    to_emit = report.accepted if not emit_unverified else emitted

    if args.diff:
        sys.stdout.write(_render_diff(to_emit, root))
        if report.rejected or report.skipped:
            print(
                f"# boundsmith: {len(report.rejected)} rejected by verification, "
                f"{len(report.skipped)} skipped; run --check for details",
                file=sys.stderr,
            )
        return 0

    if args.apply:
        # With --json, stdout must stay parseable, so progress goes to stderr.
        stream = sys.stderr if args.json else sys.stdout
        changed = _apply(to_emit)
        for path in changed:
            print(f"boundsmith: rewrote {os.path.relpath(path, root)}", file=stream)
        if not changed:
            print("boundsmith: nothing to apply", file=stream)

    if args.json:
        print(render_json(report))
    else:
        print(render_text(report, colour=colour, verbose=args.verbose))

    return 0


def _resolve_passes(spec: str) -> list[str]:
    names = [n.strip() for n in spec.split(",") if n.strip()]
    for name in names:
        if name not in PASSES:
            raise KeyError(name)
    return names


def _group_edits(candidates) -> dict[str, list[Edit]]:
    from .verify import _dedupe_insertions

    by_path: dict[str, list[Edit]] = {}
    for candidate in candidates:
        for edit in candidate.edits:
            by_path.setdefault(edit.path, []).append(edit)
    return {path: _dedupe_insertions(edits) for path, edits in by_path.items()}


def _render_diff(candidates, root: str) -> str:
    out: list[str] = []
    for path, edits in sorted(_group_edits(candidates).items()):
        with open(path, "rb") as fh:
            before = fh.read()
        after = apply_edits(before, edits)
        out.append(unified_diff(os.path.relpath(path, root), before, after))
    return "".join(out)


def _apply(candidates) -> list[str]:
    changed: list[str] = []
    for path, edits in sorted(_group_edits(candidates).items()):
        with open(path, "rb") as fh:
            before = fh.read()
        after = apply_edits(before, edits)
        if after != before:
            with open(path, "wb") as fh:
                fh.write(after)
            changed.append(path)
    return changed


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
