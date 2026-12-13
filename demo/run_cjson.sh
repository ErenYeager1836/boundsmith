#!/bin/sh
# Reproduce the cJSON demonstration: the harness REJECTS the only candidate,
# because cJSON builds as C89 where glibc hides the C99 snprintf.
set -eu

COMMIT=6d9f2443ab071f86e5d9b43025a40929ec41c46c
ROOT=$(cd "$(dirname "$0")/.." && pwd)
WORK="$ROOT/demo/workdir/cJSON"

rm -rf "$WORK"
mkdir -p "$(dirname "$WORK")"
git clone -q https://github.com/DaveGamble/cJSON.git "$WORK"
git -C "$WORK" checkout -q "$COMMIT"
cd "$WORK"

# Take cJSON's real flags (-std=c89 -pedantic -Werror ...) from CMake, then
# discard the configured build tree: a copied build directory records absolute
# paths to the original source, which boundsmith refuses to verify against.
cmake -S . -B cdb -DCMAKE_EXPORT_COMPILE_COMMANDS=ON -DENABLE_CJSON_TEST=On >/dev/null 2>&1
cp cdb/compile_commands.json .
rm -rf cdb

echo "== boundsmith, full verification =="
PYTHONPATH="$ROOT/src" python3 -m boundsmith.cli cJSON.c cJSON_Utils.c \
  --project-root . \
  --verify full \
  --test-cmd 'cmake -S . -B bs-verify -DENABLE_CJSON_TEST=On >/dev/null 2>&1 && cmake --build bs-verify -j4 >/dev/null 2>&1 && ctest --test-dir bs-verify' \
  --timeout 900 \
  --no-colour

echo
echo "cJSON is unchanged (nothing was verified, so nothing could be applied):"
git -C "$WORK" status --short
