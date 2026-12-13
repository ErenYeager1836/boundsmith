"""The verification harness.

This is the part of boundsmith that makes it something other than a linter
with a fix-it. A candidate rewrite is not output until it has survived, in a
throwaway copy of the project:

``compile`` gate
    the rewritten translation unit still compiles, using the project's own
    flags from ``compile_commands.json`` where one exists;

``test`` gate
    the project's own test command still succeeds.

A candidate that fails either gate is marked ``rejected`` and reported as
rejected. It is never written to disk and never printed as a diff.

What this does and does not establish
-------------------------------------
Passing both gates is **evidence, not proof**. It shows the rewrite is
well-typed and does not regress the behaviour the project's tests actually
observe. It cannot show semantic equivalence: a project whose tests never
exercise a rewritten path will happily accept a rewrite that changes
behaviour there. The harness's value is bounded by the test suite's coverage,
and boundsmith reports the baseline so that bound is visible.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field

from .compiledb import CompilationDatabase, CompileCommand
from .edits import Edit, OverlappingEditError, apply_edits
from .transforms.base import Candidate

#: Verification depth.
LEVEL_NONE = "none"
LEVEL_COMPILE = "compile"
LEVEL_FULL = "full"
LEVELS = (LEVEL_NONE, LEVEL_COMPILE, LEVEL_FULL)


@dataclass
class GateResult:
    """Outcome of one gate."""

    name: str
    ok: bool
    detail: str = ""
    duration: float = 0.0

    @property
    def summary(self) -> str:
        return f"{self.name}: {'pass' if self.ok else 'FAIL'}"


@dataclass
class VerifyResult:
    ok: bool
    gates: list[GateResult] = field(default_factory=list)

    @property
    def detail(self) -> str:
        failed = [g for g in self.gates if not g.ok]
        if not failed:
            return ", ".join(g.summary for g in self.gates) or "no gates run"
        return "; ".join(f"{g.name} gate failed: {g.detail}" for g in failed)


class VerificationUnavailable(RuntimeError):
    """The harness cannot run, e.g. the pristine baseline already fails."""


def _run(argv, cwd: str, timeout: int, shell: bool = False):
    try:
        proc = subprocess.run(
            argv,
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=timeout,
            shell=shell,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return None, f"timed out after {timeout}s"
    except OSError as exc:
        return None, f"could not execute: {exc}"
    output = (proc.stdout or "") + (proc.stderr or "")
    return proc.returncode, output


def _tail(text: str, lines: int = 12, width: int = 2000) -> str:
    kept = [ln for ln in text.splitlines() if ln.strip()][-lines:]
    return "\n".join(kept)[-width:]


class Verifier:
    """Runs candidate rewrites against the compile and test gates.

    A single pristine copy of the project is made once; between candidates
    only the files a candidate touched are restored. Copying the whole tree
    per candidate would be correct but needlessly slow, and restoring exact
    original bytes is equally sound.
    """

    def __init__(
        self,
        project_root: str,
        *,
        level: str = LEVEL_COMPILE,
        compile_db: CompilationDatabase | None = None,
        build_cmd: str | None = None,
        test_cmd: str | None = None,
        extra_cflags: list[str] | None = None,
        timeout: int = 900,
    ):
        if level not in LEVELS:
            raise ValueError(f"unknown verification level {level!r}")
        self.project_root = os.path.realpath(project_root)
        self.level = level
        self.compile_db = compile_db
        self.build_cmd = build_cmd
        self.test_cmd = test_cmd
        self.extra_cflags = list(extra_cflags or [])
        self.timeout = timeout
        self._workspace: str | None = None
        self._pristine: dict[str, bytes] = {}
        self.baseline: VerifyResult | None = None

    # -- workspace management -------------------------------------------------

    def __enter__(self) -> Verifier:
        if self.level != LEVEL_NONE:
            self._workspace = tempfile.mkdtemp(prefix="boundsmith-verify-")
            dest = os.path.join(self._workspace, "project")
            shutil.copytree(
                self.project_root,
                dest,
                symlinks=True,
                ignore=shutil.ignore_patterns(".git", ".hg", ".svn", "__pycache__"),
            )
            self._workspace = dest
        return self

    def __exit__(self, *exc) -> None:
        self.cleanup()

    def cleanup(self) -> None:
        if self._workspace:
            shutil.rmtree(os.path.dirname(self._workspace), ignore_errors=True)
            self._workspace = None

    @property
    def workspace(self) -> str:
        if self._workspace is None:
            raise VerificationUnavailable("verifier used outside its context manager")
        return self._workspace

    def _mirror(self, path: str) -> str:
        """Path of ``path`` inside the throwaway workspace."""
        rel = os.path.relpath(os.path.realpath(path), self.project_root)
        if rel.startswith(".."):
            raise VerificationUnavailable(
                f"{path} is outside the project root {self.project_root}; "
                "pass --project-root so the harness can copy it"
            )
        return os.path.join(self.workspace, rel)

    def _stage(self, edits: list[Edit]) -> list[str]:
        """Apply ``edits`` in the workspace, remembering pristine contents."""
        by_path: dict[str, list[Edit]] = {}
        for edit in edits:
            by_path.setdefault(edit.path, []).append(edit)

        touched: list[str] = []
        for path, group in by_path.items():
            mirrored = self._mirror(path)
            if mirrored not in self._pristine:
                with open(mirrored, "rb") as fh:
                    self._pristine[mirrored] = fh.read()
            rewritten = apply_edits(self._pristine[mirrored], group)
            with open(mirrored, "wb") as fh:
                fh.write(rewritten)
            touched.append(mirrored)
        return touched

    def _restore(self) -> None:
        for path, data in self._pristine.items():
            with open(path, "wb") as fh:
                fh.write(data)

    # -- gates ----------------------------------------------------------------

    def _compile_gate(self, source_paths: list[str]) -> GateResult:
        for path in source_paths:
            mirrored = self._mirror(path)
            entry = self.compile_db.lookup(path) if self.compile_db else None
            if entry is not None:
                cwd = self._mirror_directory(entry)
                argv = entry.syntax_only_argv(mirrored, cwd)
            else:
                cwd = self.workspace
                argv = self._fallback_argv(mirrored)
            code, output = _run(argv, cwd=cwd, timeout=self.timeout)
            if code != 0:
                which = "project flags" if entry is not None else "inferred flags"
                return GateResult(
                    "compile",
                    False,
                    f"{os.path.basename(path)} does not compile ({which}): {_tail(output)}",
                )
        return GateResult("compile", True, f"{len(source_paths)} translation unit(s)")

    def _mirror_directory(self, entry: CompileCommand) -> str:
        """Working directory for a compile command, inside the workspace.

        A compilation database usually records a build directory. It need not
        have been copied (it may not even exist any more), but the compiler
        still has to be able to chdir into it, so create it on demand.
        """
        try:
            mirrored = self._mirror(entry.directory)
        except VerificationUnavailable:
            return self.workspace
        os.makedirs(mirrored, exist_ok=True)
        return mirrored

    def _fallback_argv(self, mirrored: str) -> list[str]:
        is_cxx = os.path.splitext(mirrored)[1].lower() in {
            ".cc",
            ".cpp",
            ".cxx",
            ".c++",
        }
        compiler = "clang++" if is_cxx else "clang"
        std = "-std=c++20" if is_cxx else "-std=c11"
        return [compiler, std, *self.extra_cflags, "-fsyntax-only", mirrored]

    def _build_gate(self) -> GateResult:
        if not self.build_cmd:
            return GateResult("build", True, "no build command configured")
        code, output = _run(self.build_cmd, cwd=self.workspace, timeout=self.timeout, shell=True)
        if code != 0:
            return GateResult("build", False, _tail(output))
        return GateResult("build", True, "")

    def _test_gate(self) -> GateResult:
        if not self.test_cmd:
            return GateResult("test", True, "no test command configured")
        code, output = _run(self.test_cmd, cwd=self.workspace, timeout=self.timeout, shell=True)
        if code != 0:
            return GateResult("test", False, _tail(output))
        return GateResult("test", True, "")

    # -- public API -----------------------------------------------------------

    def run_baseline(self, source_paths: list[str]) -> VerifyResult:
        """Verify the *unmodified* project, so gate failures mean something.

        Without this, a project that does not build would have every candidate
        rejected and boundsmith would report a confident, meaningless zero.
        """
        if self.level == LEVEL_NONE:
            self.baseline = VerifyResult(True, [GateResult("baseline", True, "skipped")])
            return self.baseline

        if self.level == LEVEL_FULL:
            self._reject_stale_build_dirs()

        gates = [self._compile_gate(source_paths)]
        if self.level == LEVEL_FULL:
            gates.append(self._build_gate())
            gates.append(self._test_gate())
        result = VerifyResult(all(g.ok for g in gates), gates)
        self.baseline = result
        if not result.ok:
            raise VerificationUnavailable(
                "the pristine project does not pass its own gates, so boundsmith cannot "
                f"attribute any failure to a rewrite -- {result.detail}"
            )
        return result

    def _reject_stale_build_dirs(self) -> None:
        """Refuse to run if a copied build directory points at the original tree.

        A configured CMake (or Ninja, or Autotools) build directory records
        absolute paths. Copied into the workspace, it still refers to the real
        project, so ``ctest`` in the copy would rebuild and test the
        *unmodified* sources -- the gate would pass for every candidate,
        including ones that do not even compile, and boundsmith would report
        confident nonsense.

        A vacuous gate is worse than no gate, so this is a hard error with
        instructions rather than a warning.
        """
        offenders: list[str] = []
        for root, dirs, files in os.walk(self.workspace):
            dirs[:] = [d for d in dirs if d not in {".git", "__pycache__"}]
            for name in ("CMakeCache.txt", "build.ninja", "config.status"):
                if name not in files:
                    continue
                path = os.path.join(root, name)
                if self._references_outside_workspace(path):
                    offenders.append(os.path.relpath(path, self.workspace))

        if offenders:
            listed = ", ".join(sorted(offenders)[:4])
            raise VerificationUnavailable(
                "the project contains a configured build directory that records absolute "
                f"paths to the original source tree ({listed}). Copied into the "
                "verification workspace it would build and test the ORIGINAL sources, so "
                "every candidate would pass a gate that checked nothing. Make --test-cmd "
                "configure a fresh build directory inside the workspace (for CMake: "
                "'cmake -S . -B bs-verify && cmake --build bs-verify && ctest --test-dir "
                "bs-verify'), or remove the stale build directory before running"
            )

    def _references_outside_workspace(self, path: str) -> bool:
        try:
            with open(path, "rb") as fh:
                blob = fh.read(400_000)
        except OSError:  # pragma: no cover
            return False
        needle = os.fsencode(self.project_root)
        return needle in blob

    def verify(self, edits: list[Edit]) -> VerifyResult:
        """Verify one candidate (or a combined set) in isolation."""
        if self.level == LEVEL_NONE:
            return VerifyResult(True, [GateResult("verification", True, "disabled")])

        source_paths = sorted({e.path for e in edits})
        try:
            try:
                self._stage(edits)
            except OverlappingEditError as exc:
                # Two rewrites want to edit the same bytes. Neither can be
                # applied without silently discarding the other, so this is a
                # rejection, not a crash.
                return VerifyResult(
                    False,
                    [GateResult("stage", False, f"conflicting rewrites: {exc}")],
                )
            gates = [self._compile_gate(source_paths)]
            if self.level == LEVEL_FULL and gates[0].ok:
                gates.append(self._build_gate())
                if gates[-1].ok:
                    gates.append(self._test_gate())
            return VerifyResult(all(g.ok for g in gates), gates)
        finally:
            self._restore()

    def verify_candidates(self, candidates: list[Candidate]) -> list[Candidate]:
        """Verify each candidate individually, then the accepted set together.

        Individual verification is what lets boundsmith attribute a failure to
        a specific rewrite. The combined pass catches interactions between
        rewrites that are each fine alone -- for instance two candidates that
        both want to insert the same include.
        """
        for candidate in candidates:
            result = self.verify(candidate.edits)
            candidate.verdict = "accepted" if result.ok else "rejected"
            candidate.verdict_detail = result.detail

        accepted = [c for c in candidates if c.accepted]
        if self.level == LEVEL_NONE or len(accepted) < 2:
            return candidates

        combined = [e for c in accepted for e in c.edits]
        combined = _dedupe_insertions(combined)
        result = self.verify(combined)
        if not result.ok:
            for candidate in accepted:
                candidate.verdict = "rejected"
                candidate.verdict_detail = (
                    "passed alone but the accepted set does not verify together: "
                    + result.detail
                )
        return candidates


def _dedupe_insertions(edits: list[Edit]) -> list[Edit]:
    """Collapse identical insertions (e.g. the same added include).

    Two candidates in one file may each carry an ``#include <stdio.h>``
    insertion so that either is self-sufficient alone. Applied together the
    duplicate is harmless to the compiler but noisy in a diff, so it is
    dropped.
    """
    seen: set[tuple[str, int, int, str]] = set()
    out: list[Edit] = []
    for edit in edits:
        key = (edit.path, edit.start, edit.end, edit.new_text)
        if edit.is_insertion and key in seen:
            continue
        seen.add(key)
        out.append(edit)
    return out
