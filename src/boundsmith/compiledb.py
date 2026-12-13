"""``compile_commands.json`` handling.

Compiling a candidate rewrite with flags that differ from the project's real
flags would make the compile gate meaningless -- a missing ``-I`` turns a
genuine success into a spurious failure, and a missing ``-D`` can hide a real
one. So when a compilation database is present boundsmith reuses the project's
exact command, and when it is absent it says so rather than pretending.
"""

from __future__ import annotations

import json
import os
import shlex
from dataclasses import dataclass

#: Flags that make no sense when we are re-compiling into a throwaway output,
#: or that would write artefacts back into the project.
_DROP_WITH_VALUE = {"-o", "-MF", "-MT", "-MQ", "-MJ", "--serialize-diagnostics"}
_DROP_FLAGS = {"-c", "-MD", "-MMD", "-MP", "-MG"}


@dataclass(frozen=True)
class CompileCommand:
    """One translation unit's compilation, as the project performs it."""

    file: str
    directory: str
    arguments: list[str]

    @property
    def compiler(self) -> str:
        return self.arguments[0] if self.arguments else "cc"

    def parse_args(self) -> list[str]:
        """Flags suitable for handing to libclang (compiler and input dropped)."""
        out: list[str] = []
        skip_next = False
        for arg in self.arguments[1:]:
            if skip_next:
                skip_next = False
                continue
            if arg in _DROP_WITH_VALUE:
                skip_next = True
                continue
            if arg in _DROP_FLAGS:
                continue
            if os.path.realpath(os.path.join(self.directory, arg)) == os.path.realpath(
                os.path.join(self.directory, self.file)
            ):
                continue
            out.append(arg)
        return out

    def syntax_only_argv(self, source: str, directory: str) -> list[str]:
        """Command that type-checks ``source`` with this TU's real flags."""
        return [self.compiler, *self.parse_args(), "-fsyntax-only", source]

    def object_argv(self, source: str, output: str) -> list[str]:
        """Command that fully compiles ``source`` to ``output``."""
        return [self.compiler, *self.parse_args(), "-c", source, "-o", output]


class CompilationDatabase:
    """A parsed ``compile_commands.json``."""

    def __init__(self, entries: list[CompileCommand], path: str | None = None):
        self.path = path
        self._by_file: dict[str, CompileCommand] = {}
        for entry in entries:
            self._by_file.setdefault(self._norm(entry.directory, entry.file), entry)

    @staticmethod
    def _norm(directory: str, file: str) -> str:
        return os.path.realpath(os.path.join(directory, file))

    def __len__(self) -> int:
        return len(self._by_file)

    @property
    def files(self) -> list[str]:
        return sorted(self._by_file)

    def lookup(self, path: str) -> CompileCommand | None:
        return self._by_file.get(os.path.realpath(path))

    @classmethod
    def find(cls, start: str) -> CompilationDatabase | None:
        """Search ``start`` and its ancestors (plus ``build/``) for a database."""
        here = os.path.realpath(start)
        if os.path.isfile(here):
            here = os.path.dirname(here)
        while True:
            for candidate in (
                os.path.join(here, "compile_commands.json"),
                os.path.join(here, "build", "compile_commands.json"),
            ):
                if os.path.isfile(candidate):
                    return cls.load(candidate)
            parent = os.path.dirname(here)
            if parent == here:
                return None
            here = parent

    @classmethod
    def load(cls, path: str) -> CompilationDatabase:
        with open(path, encoding="utf-8") as fh:
            raw = json.load(fh)
        entries: list[CompileCommand] = []
        for item in raw:
            directory = item.get("directory", os.path.dirname(path))
            file = item.get("file")
            if not file:
                continue
            if "arguments" in item:
                arguments = list(item["arguments"])
            elif "command" in item:
                arguments = shlex.split(item["command"])
            else:
                continue
            entries.append(
                CompileCommand(file=file, directory=directory, arguments=arguments)
            )
        return cls(entries, path=path)
