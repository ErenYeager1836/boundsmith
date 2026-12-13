#!/bin/sh
# Reproduce the mpc demonstration: rewrites verified against the project's own
# test suite, then applied.
set -eu

COMMIT=1049534fc56b1971345c7aaa792dea55d6f9b7bc
ROOT=$(cd "$(dirname "$0")/.." && pwd)
WORK="$ROOT/demo/workdir/mpc"

rm -rf "$WORK"
mkdir -p "$(dirname "$WORK")"
git clone -q https://github.com/orangeduck/mpc.git "$WORK"
git -C "$WORK" checkout -q "$COMMIT"
cd "$WORK"

# mpc defaults to STD=-ansi (C89), where glibc hides the C99 snprintf that the
# bounded rewrites need. STD is explicitly overridable in mpc's Makefile, so the
# demonstration builds it as C99 -- and says so.
STD=-std=c99

echo "== baseline =="
make clean >/dev/null 2>&1 || true
make STD="$STD" check 2>&1 | tail -8

# A compilation database mirroring mpc's own test compile line, which is
# CFLAGS with -Werror filtered out (see the Makefile's $(DIST)/test-file rule).
python3 - "$STD" <<'PY'
import glob, json, os, sys
std = sys.argv[1]
root = os.getcwd()
flags = (std + " -pedantic -O3 -g -Wall -Wextra -Wformat=2 -Wshadow"
         " -Wno-long-long -Wno-overlength-strings -Wno-format-nonliteral -Wcast-align"
         " -Wwrite-strings -Wstrict-prototypes -Wold-style-definition -Wredundant-decls"
         " -Wnested-externs -Wmissing-include-dirs -Wswitch-default").split()
files = sorted(glob.glob("tests/*.c")) + ["mpc.c"]
db = [{"directory": root, "file": os.path.join(root, f),
       "arguments": ["cc", *flags, "-c", os.path.join(root, f),
                     "-o", f.replace("/", "_") + ".o"]}
      for f in files]
json.dump(db, open("compile_commands.json", "w"), indent=1)
print(f"compile_commands.json: {len(db)} entries")
PY

make clean >/dev/null 2>&1 || true

echo
echo "== boundsmith, full verification =="
PYTHONPATH="$ROOT/src" python3 -m boundsmith.cli mpc.c tests/ \
  --project-root . \
  --verify full \
  --test-cmd "make clean >/dev/null 2>&1; make STD=$STD check" \
  --timeout 600 \
  --no-colour

echo
echo "== applying the verified rewrites =="
PYTHONPATH="$ROOT/src" python3 -m boundsmith.cli mpc.c tests/ \
  --project-root . \
  --verify full \
  --test-cmd "make clean >/dev/null 2>&1; make STD=$STD check" \
  --timeout 600 \
  --no-colour --apply >/dev/null

git -C "$WORK" --no-pager diff --stat
echo
echo "== tests after applying =="
make clean >/dev/null 2>&1 || true
make STD="$STD" check 2>&1 | tail -8
