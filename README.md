# boundsmith

[![CI](https://github.com/ErenYeager1836/boundsmith/actions/workflows/ci.yml/badge.svg)](https://github.com/ErenYeager1836/boundsmith/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python: 3.10+](https://img.shields.io/badge/python-3.10+-blue.svg)](https://www.python.org/)
[![clang](https://img.shields.io/badge/clang-libclang%20AST-orange.svg)](https://clang.llvm.org/docs/Tooling.html)

> **A source-to-source rewriter that retrofits memory safety into existing C/C++.
> It emits working patches, not findings — and it refuses to emit a patch it has
> not first proved still compiles and still passes the project's own test suite.**

---

## Authorization notice

> [!IMPORTANT]
> `boundsmith` reads source code and, with `--apply`, rewrites it. It compiles and
> **executes the target project's test command** inside a throwaway copy of the tree,
> so only point it at code you trust and are authorized to modify. It makes no network
> calls. Without `--apply` it never writes to your files.

---

## What it does

This is not a static analyzer. There is no finding list, no severity column, no SARIF.
It produces a patch:

Real output, from the [mpc demonstration](#real-world-demonstration) below:

```diff
-    sprintf(assert_err_buff,
-      "        %i. Assert [ %s ] (%s:%i)\n",
-      assert_err_num+1, expr, file, line );
-    strcat(assert_err, assert_err_buff);
+    snprintf(assert_err_buff, sizeof(assert_err_buff), "        %i. Assert [ %s ] (%s:%i)\n", assert_err_num+1, expr, file, line);
+    strncat(assert_err, assert_err_buff, sizeof(assert_err) - strlen(assert_err) - 1);
```

Note the second line: boundsmith re-emits the argument list on one line, so a multi-line
call is reflowed. That is cosmetic, but it is in your diff; run your formatter afterwards.

Every hunk comes with its justification and the gates it passed:

```
VERIFIED (10)
  tests/ptest.c:117  [BS003]  in pt_assert_run()
    why:    sprintf() performs no bounds check. Destination size is known:
            var 'assert_err_buff' declared as 'char[2048]' (2048 bytes).
            Bound emitted as sizeof(assert_err_buff) so it tracks the declaration.
    gates:  compile: pass, build: pass, test: pass
```

Each rewrite was applied to a copy of the project, recompiled with the project's own
flags, and run through the project's own test suite **before** being offered to you.
Anything that failed either gate is reported as rejected and is never emitted.

---

## Honest prior art

This space is not empty, and parts of what boundsmith does are already done — in some
cases better, by people with far more resources. Before writing any code I surveyed the
landscape and ran experiments against the tools installed on this machine
(clang/clang-tidy 23.1.5). Here is what I found, stated plainly.

### What already auto-fixes this, and how far it gets

| Tool | What it does | Overlap with boundsmith |
| :--- | :--- | :--- |
| [**Chromium "spanification"**](https://chromium.googlesource.com/chromium/src/+/main/docs/unsafe_buffers.md) | Chromium-wide effort to convert `T* ptr, size_t len` → `base::span<T>`, `memcpy` → `span::copy_from`, etc. Backed by the `tools/clang/spanify` rewriter (built on the `rewrite_raw_ptr_fields`/MiraclePtr LibTooling infrastructure) plus a large amount of hand conversion and `UNSAFE_TODO()` escape hatches. | **Directly adjacent and far ahead** for transformation 2. Chromium's rewriter is LibTooling-based, Chromium-specific (`base::span`, `base::raw_span`, `base::HeapArray`), and operates at a scale this does not approach. |
| [**clang `-Wunsafe-buffer-usage`**](https://clang.llvm.org/docs/SafeBuffers.html) + `-fsafe-buffer-usage-suggestions` | Warns on unsafe buffer access and **emits real `std::span` fix-its** for pointer parameters and locals. | **Substantial overlap with transformation 2.** Verified on this machine: it emits `change type of 'p' to 'std::span'` with a concrete fix-it. See the measurement below. |
| [**clang-tidy** `bugprone-unsafe-functions`, `clang-analyzer-security.insecureAPI.*`, `cppcoreguidelines-pro-bounds-*`](https://clang.llvm.org/extra/clang-tidy/) | Flags `strcpy`/`strcat`/`sprintf`/`gets`, pointer arithmetic, array decay. Recommends Annex K (`strcpy_s`) or `strlcpy`. | **Detection overlap is total** for transformation 1 — it finds exactly the same calls. See the measurement below for the fix-it gap. |
| [**C2Rust**](https://github.com/immunant/c2rust) / Corrode | Transpile C to Rust. C2Rust's output is `unsafe` Rust that mirrors the C, providing no memory safety by itself; lifting it to safe Rust is the hard, partly-manual follow-on step. | **Different strategy** — leave the language vs. harden in place. Not a competitor, a fork in the road. |
| Annex K / `strcpy_s`, `strlcpy`/`strlcat` | Bounded replacements for the unchecked calls. | These are *targets* a rewrite can aim at, not rewriters. boundsmith targets ISO C `snprintf`/`strncat` instead, because Annex K is optional and unimplemented on glibc, and `strlcpy` is non-standard. |

**Not found.** I searched for Trail of Bits work on automated memory-safety rewriting of
C/C++ and found no tool matching this description (what turned up was general C-to-Rust
research that cites C2Rust). That is a statement about my search, not proof that none
exists; if you know of one, I would like to compare against it.

### The measurement that justifies this tool

Two experiments on this machine (clang 23.1.5), both reproducible in seconds.

**1. clang-tidy detects transformation 1's patterns but does not fix them.** Given a file
with `strcpy`, `strcat` and `sprintf` into fixed-size arrays:

```console
$ clang-tidy -checks='-*,bugprone-unsafe-functions,clang-analyzer-security.insecureAPI.*' --fix t.c -- -std=c11
3 warnings generated.
warning: Call to function 'strcpy' is insecure as it does not provide bounding of the memory buffer...
warning: Call to function 'sprintf' is insecure as it does not provide bounding...
warning: Call to function 'strcat' is insecure as it does not provide bounding...

$ diff t.c t_fixed.c
# (no output — clang-tidy --fix changed nothing)
```

All three checks are **diagnostic-only**: they carry no `FixItHint`, so `--fix` is a no-op.
That is a defensible choice on their part — the correct bound depends on the destination
buffer's extent, which the check does not establish. Establishing that extent, and
refusing when it cannot be established, is what boundsmith adds here.

**2. clang already emits the `std::span` fix-it that transformation 2 produces.**

```console
$ clang++ -std=c++20 -c s.cpp -Wunsafe-buffer-usage -fsafe-buffer-usage-suggestions
s.cpp:2:14: warning: 'p' is an unsafe pointer used for buffer access
    2 | int sum(int *p, size_t n) {
      |         ~~~~~^
      |         std::span<int> p
```

So the honest conclusion, stated as plainly as I can:

> **clang-tidy already detects every pattern transformation 1 targets, and clang already
> emits the core parameter fix-it for transformation 2. boundsmith's contribution is
> narrower than "a memory-safety rewriter" sounds:**
>
> 1. **For transformation 1 — the actual new capability.** No tool I found auto-fixes
>    `strcpy`/`strcat`/`sprintf` into bounded form, because doing it safely requires
>    deciding the destination's size and refusing when you cannot. That decision, and the
>    refusal, is this tool's real content.
> 2. **For transformation 2 — a gap-filler, not an invention.** clang's fix-it retypes the
>    parameter but leaves the now-redundant length parameter in the signature and does not
>    touch call sites, so the fix-it alone **does not compile**. boundsmith removes the
>    length parameter, rewrites its uses to `.size()`, and updates call sites. If you only
>    want the parameter retyped, **use clang's fix-it — it has full Sema information that
>    this tool does not.**
> 3. **The verification harness.** This is the part I have not seen packaged elsewhere for
>    these transformations: no rewrite is emitted until the rewritten tree has been
>    recompiled with the project's real flags and the project's own tests have passed.
>
> If you want findings, use clang-tidy. If you are in Chromium, use spanify. If you want
> a patch whose every hunk has been compile- and test-verified before you see it, that is
> what this is for.

---

## Install

```bash
git clone https://github.com/ErenYeager1836/boundsmith.git
cd boundsmith
pip install -e .
```

Needs a working `libclang` with Python bindings and a `clang`/`clang++` driver on `PATH`
(the compile gate shells out to the real driver). On Arch: `pacman -S clang python-clang`.
On Debian/Ubuntu: `apt install clang libclang-dev && pip install libclang`.

If the bindings cannot find the shared library, point them at it:

```bash
export BOUNDSMITH_LIBCLANG=/usr/lib/libclang.so
```

---

## Usage

```bash
# Report only. Never writes. This is the default.
boundsmith src/

# Unified diff of the verified rewrites, to stdout
boundsmith src/ --diff > bounded.patch

# Write the verified rewrites to disk
boundsmith src/ --apply

# Full verification: compile with the project's flags, then run its tests
boundsmith src/ --verify full \
  --test-cmd 'make check' \
  --project-root .
```

| Flag | Effect |
| :--- | :--- |
| `--check` | Analyse and report. Default; changes nothing. |
| `--diff` | Unified diff of verified rewrites on stdout. `git apply`-clean. |
| `--apply` | Write verified rewrites to disk. |
| `--verify none\|compile\|full` | Gate depth. `compile` (default) re-typechecks the TU; `full` adds the build and test gates. `none` emits nothing as verified — candidates are labelled `unverified`. |
| `--test-cmd` | Shell command for the test gate, run in the workspace root. |
| `--build-cmd` | Shell command for the build gate. |
| `--compile-commands` | Path to `compile_commands.json`. Autodetected (including `build/`) when omitted. |
| `--passes cstring,span` | Which transformations to run. |
| `--json` | Machine-readable report, including every refusal and its reason. |
| `-v` | Full skip reasons rather than truncated ones. |

---

## Transformations

### 1. Unchecked C string operations → bounded equivalents

| Rule | Call | Rewrite |
| :--- | :--- | :--- |
| `BS001` | `strcpy(d, s)` | `snprintf(d, sizeof(d), "%s", s)` |
| `BS002` | `strcat(d, s)` | `strncat(d, s, sizeof(d) - strlen(d) - 1)` |
| `BS003` | `sprintf(d, f, …)` | `snprintf(d, sizeof(d), f, …)` |
| `BS004` | `gets(d)` | `fgets(d, sizeof(d), stdin)` |

A rewrite is emitted **only** if all of the following hold. Any failure is reported as a
skip with its reason — never a guess:

1. **The destination's size is statically known.** The destination must resolve to a
   `VarDecl` or `FieldDecl` whose canonical type is a fixed-extent array of a byte type.
   A byte-pointer cast (`(char *)raw`) is looked through, but `sizeof` is then spelled on
   the *uncast* operand.
2. **The return value is discarded.** The replacements return `int`, not `char *`.
3. **The call is not inside a macro expansion.**
4. **The translation unit does not define its own `strcpy`** (etc.).
5. **The replacement is declared**, or boundsmith adds the header that declares it.

The bound is emitted as `sizeof(dest)` rather than a literal, so it stays correct if the
declaration's extent later changes.

#### The trap this is really about

libclang reports a parameter written `char dst[16]` as a `ConstantArrayType` with
`element_count == 16`, because that is what the programmer wrote. But C adjusts array
parameters to pointers, so **inside the function `sizeof(dst)` is 8, not 16**:

```console
$ cat sz.c
void g(char param[16]) { printf("%zu\n", sizeof(param)); }
int main(void){ char buf[16]; printf("%zu\n", sizeof(buf)); g(buf); }
$ ./sz
16      <- local array
8       <- same declaration, as a parameter
```

A tool that trusted the AST's element count would emit
`snprintf(dst, sizeof(dst), "%s", src)` with a bound of 8 on a caller-owned buffer: a
wrong bound that compiles cleanly and passes most test suites. That is strictly worse
than leaving the `strcpy` alone, which is why `PARM_DECL` destinations are refused
outright and the refusal is pinned by a test.

### 2. `(T* ptr, size_t len)` parameter pairs → `std::span<T>` (C++20)

```cpp
static int sum(const int *p, size_t n) {      static int sum(std::span<const int> p) {
  int t = 0;                                    int t = 0;
  for (size_t i = 0; i < n; ++i)         ->     for (size_t i = 0; i < p.size(); ++i)
    t += p[i];                                    t += p[i];
  return t;                                     return t;
}                                             }

sum(values, 4);                               sum(std::span<const int>(values, 4));
```

Deliberately narrow, because getting this wrong changes a function's ABI:

- **internal linkage only** (`static`, or anonymous namespace). A non-static function can
  be called from a translation unit boundsmith is not looking at, and it has no
  whole-program view.
- the pointer parameter's **every** use is a subscript base — no assignment, address-of,
  arithmetic, or being passed on;
- the length parameter's **every** use is inside a comparison;
- free functions with a body; not variadic, not templates, not methods.

As stated above: clang's own fix-it already produces the parameter type change. The
increment here is removing the length parameter, rewriting its uses, and fixing call
sites so the result compiles.

### 3. `new`/`delete` → `std::unique_ptr` — **not implemented**

Deferred, deliberately. Doing it correctly requires escape analysis (does the pointer
leave the function? is ownership transferred? is it `delete`d on every path?) that
boundsmith's single-TU, no-dataflow design cannot support. A half-correct version of this
transformation would change ownership semantics while still compiling and still passing
tests — exactly the failure mode the rest of the tool is built to avoid. One accurate
transformation plus a working harness beats three unreliable ones.

---

## The verification harness

For each candidate, in a throwaway copy of the project:

1. **Baseline first.** The *pristine* tree is compiled, built and tested before anything
   is rewritten. If the baseline fails, boundsmith **emits nothing** and says why —
   without a passing baseline, a gate failure cannot be attributed to a rewrite, and a
   confident "0 verified" would be meaningless.
2. **Compile gate.** The rewritten TU is recompiled with the project's exact flags from
   `compile_commands.json`. Flags matter: a missing `-D` can hide a real failure, and a
   missing `-I` can invent one.
3. **Build + test gate** (`--verify full`). The project's own build and test commands run
   in the workspace.
4. **Each candidate alone, then all together.** Individual verification is what lets a
   failure be attributed to a specific rewrite; the combined pass catches rewrites that
   are each fine alone but conflict together.

Failures are **rejections**, reported with the compiler or test output that caused them.

### Guard: a gate that cannot fail is worse than no gate

A configured build directory records absolute paths. Copied into the verification
workspace it still points at the *original* tree, so the test command would rebuild and
test unmodified sources and **every candidate would pass**. This is not hypothetical — it
is measured:

```console
$ cp -r cJSON /tmp/copy && echo 'THIS IS NOT VALID C' >> /tmp/copy/cJSON.c
$ cd /tmp/copy/build && ctest
100% tests passed out of 19          # testing the original directory, not the copy
```

boundsmith refuses to run the full gate when it detects such a directory, and tells you
how to fix it (configure a fresh build directory inside the workspace). This is a hard
error, not a warning.

---

## Real-world demonstration

Two real projects, both run with the full compile + build + test gate. Reproduce either
with the scripts in [`demo/`](demo/): each clones the project at the pinned commit,
establishes its baseline, and runs boundsmith.

### orangeduck/mpc: rewrites verified and applied

| | |
| :--- | :--- |
| Project | [orangeduck/mpc](https://github.com/orangeduck/mpc), a parser-combinator library (BSD-2) |
| Commit | `1049534fc56b1971345c7aaa792dea55d6f9b7bc` |
| Files analysed | `mpc.c` and `tests/*.c` (7 translation units, one `compile_commands.json` entry each) |
| Baseline (pristine) | compile, build and test all pass: 4 suites, 30 tests, 142 asserts |
| **Proposed** | **10**: 4 x `strcpy`, 4 x `sprintf`, 2 x `strcat` |
| **Verified and applied** | **10** (compile, build and test gates all passed for each, and for the set together) |
| **Rejected** | **0** |
| Skipped (refused) | **50**: 44 pointer destinations with no recoverable size (mpc allocates its strings on the heap), 5 destinations that are not a plain variable or member access (e.g. `xs[0]`, `*o`), 1 array parameter |
| After applying | 1 file changed (`tests/ptest.c`, +10/-15); rebuilt from clean: still **4/4 suites, 30/30 tests, 142/142 asserts** |
| Re-run after applying | 0 candidates: the rewrite is a fixed point |

All 10 landed in mpc's own test harness (`tests/ptest.c`), into fixed
`static char[2048]` buffers. **None landed in the library itself (`mpc.c`)**, because the
library builds its strings on the heap and boundsmith refuses a destination whose size it
cannot read from a declaration. That is the honest shape of the result: the tool bounded
the calls it could prove, and left 50 it could not. It did not make mpc's library any
safer.

Two things about the setup, stated plainly. mpc's Makefile defaults to `-ansi` (C89), where
glibc hides the C99 `snprintf` these rewrites need; its `STD` variable is explicitly
overridable, so the demonstration builds it as `-std=c99`. And the compilation database is
hand-generated to mirror mpc's own test compile line, since mpc uses plain Make.

### DaveGamble/cJSON: the harness rejected the only candidate

| | |
| :--- | :--- |
| Project | [DaveGamble/cJSON](https://github.com/DaveGamble/cJSON) (MIT) |
| Commit | `6d9f2443ab071f86e5d9b43025a40929ec41c46c` |
| Baseline (pristine) | compile, build and test pass: 19/19 ctest |
| Proposed | 1 (`sprintf` into `static char version[15]` in `cJSON_Version()`) |
| Verified | 0 |
| **Rejected** | **1**, by the compile gate |
| Skipped (refused) | 16: 12 pointer destinations with no recoverable size (byte-pointer casts over heap buffers), 4 `sprintf` calls whose result is used (`length = sprintf(...)`) |
| Result | cJSON left unchanged |

The rewrite is correct C99 and would have been emitted by any tool that does not
recompile it. cJSON builds with `-std=c89 -pedantic -Werror`, where glibc does not declare
`snprintf`, so the project's real flags turn the rewrite into
`error: implicit declaration of function 'snprintf'`. The harness caught it and nothing
was written. This is the case that justifies the verification step, and it is also a
limit: for a C89 project the tool has nothing safe to offer.

### Projects tried

| Project | Outcome |
| :--- | :--- |
| cJSON | 1 candidate, rejected by the compile gate (above) |
| mpc | 10 candidates, all verified and applied (above) |
| inih, log.c | no applicable calls found by a `grep` for `strcpy/strcat/sprintf/gets`; not run |
| tomlc99, ccronexpr | a handful of calls each, found by `grep` but **not run through boundsmith** |

---

## What this cannot do

Read this section before trusting a patch.

- **Test-suite verification is evidence, not proof.** Passing both gates shows a rewrite
  is well-typed and does not regress the behaviour the tests *observe*. It cannot show
  semantic equivalence. A rewritten path that no test exercises is unverified in every
  meaningful sense, and the harness cannot tell you that. **The value of the evidence is
  bounded by the project's coverage.** Read the diff.
- **No whole-program analysis.** One translation unit at a time, no cross-TU call graph,
  no dataflow, no alias analysis. This is why transformation 2 is restricted to
  internal-linkage functions and transformation 3 does not exist.
- **Unknown-size destinations are skipped, by design.** Heap buffers, pointer parameters,
  VLAs, incomplete arrays, and anything behind arithmetic or a non-byte cast are refused.
  On a real codebase this is the *majority* outcome — see the numbers below. boundsmith is
  not a coverage tool; it is a correctness tool that happens to cover a little.
- **Macro-heavy code defeats it.** Any call whose source text does not literally match
  its AST location is skipped. A codebase that wraps its string operations in macros will
  yield nothing.
- **C89 projects cannot use these rewrites.** `snprintf` is C99. Under
  `-std=c89`/`-ansi`, glibc hides it and the rewrite fails to compile. The harness catches
  this (it happened on cJSON — see below), but catching it is all it can do.
- **`gets` → `fgets` changes behaviour.** `fgets` retains the trailing newline that `gets`
  strips. The rewrite is flagged with a `BEHAVIOUR CHANGE` caveat; review it by hand even
  when it is test-verified.
- **Truncation is still a behaviour change.** An input that previously overflowed now gets
  silently truncated. That is the point, but a program that *depended* on the full string
  will behave differently. Each candidate reports this caveat with the exact byte count.
- **Not a security scanner.** It will not find your bugs. It bounds a narrow, specific set
  of calls where it can prove the bound.

---

## Development

```bash
pip install -e ".[dev]"
pytest          # the suite below
ruff check src tests
```

The fixtures are **matched pairs**: for every pattern that must be rewritten there is a
near-identical twin that must *not* be, differing only in the property that makes the
rewrite unsound — array parameter, VLA, heap pointer, used return value, escaping
pointer, external linkage, non-byte cast, project-local `strcpy`, macro expansion. The
false-negative cases are pinned by tests, because a change that makes boundsmith rewrite
one of them is a correctness regression, not a coverage improvement.

`tests/test_verify.py` injects deliberately bad rewrites and asserts they are rejected,
including one that compiles cleanly but bounds a copy to 4 bytes instead of 16 so the
project's own assertion fails — with a companion test showing the compile gate alone
*would* have accepted it. Without those tests, "it verifies everything" is an unverified
claim about a verifier.

---

## License

MIT — see [LICENSE](LICENSE).
