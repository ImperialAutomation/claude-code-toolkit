#!/bin/bash
# Tests for toolkit-root.sh.
#
# Usage:
#   bin/tests/test-toolkit-root.sh
#
# Hermetic: $HOME is a temp dir, so ~/.claude/skills is whatever a case puts
# there.

set -uo pipefail

SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
TR="$SCRIPT_DIR/../toolkit-root.sh"

T=$(mktemp -d)
trap 'rm -rf "$T"' EXIT
PASS=0; FAIL=0

check() { # name expected actual
    if [[ "$2" == "$3" ]]; then echo "  PASS: $1"; PASS=$((PASS+1))
    else echo "  FAIL: $1 (expected '$2', got '$3')"; FAIL=$((FAIL+1)); fi
}

export HOME="$T/home"
mkdir -p "$HOME/.claude"

OUT=""; ERR=""; RC=0
run() { OUT=$(bash "$TR" "$@" 2>"$T/stderr"); RC=$?; ERR=$(cat "$T/stderr"); }

echo "== --help =="
run --help
check "--help exits 0" "0" "$RC"
check "--help prints a usage line" "yes" "$([[ "$OUT" == *"Usage:"* ]] && echo yes || echo no)"

echo "== usage error =="
run extra
check "an argument: exit 2" "2" "$RC"
check "an argument: nothing on stdout" "" "$OUT"
run --help extra
check "--help with an argument after it: exit 2" "2" "$RC"
run extra --help
check "--help with an argument before it: exit 2" "2" "$RC"

echo "== symlinked skills =="
TK="$T/toolkit"
mkdir -p "$TK/skills"
ln -s "$TK/skills" "$HOME/.claude/skills"
run
check "symlink: exit 0" "0" "$RC"
check "symlink: prints the parent of the resolved skills dir" "$TK" "$OUT"

echo "== symlink through a symlinked parent =="
ln -s "$TK" "$T/toolkit-link"
rm "$HOME/.claude/skills"
ln -s "$T/toolkit-link/skills" "$HOME/.claude/skills"
run
check "chained symlink: exit 0" "0" "$RC"
check "chained symlink: fully resolved" "$TK" "$OUT"

echo "== skills is a plain directory =="
rm "$HOME/.claude/skills"
mkdir "$HOME/.claude/skills"
run
check "directory: exit 0" "0" "$RC"
check "directory: prints ~/.claude" "$HOME/.claude" "$OUT"
rmdir "$HOME/.claude/skills"

echo "== skills missing =="
run
check "missing: exit 1" "1" "$RC"
check "missing: nothing on stdout" "" "$OUT"
check "missing: names the path on stderr" "yes" \
    "$([[ "$ERR" == *"$HOME/.claude/skills"* ]] && echo yes || echo no)"

echo "== dangling symlink =="
ln -s "$T/nowhere/skills" "$HOME/.claude/skills"
run
check "dangling: exit 1" "1" "$RC"
check "dangling: nothing on stdout" "" "$OUT"
check "dangling: names the dangling link on stderr" "yes" \
    "$([[ "$ERR" == *"dangling symlink or a symlink loop, pointing to $T/nowhere/skills"* ]] && echo yes || echo no)"
rm "$HOME/.claude/skills"

echo "== symlink loop =="
ln -s "$T/loop-b" "$T/loop-a"
ln -s "$T/loop-a" "$T/loop-b"
ln -s "$T/loop-a" "$HOME/.claude/skills"
run
check "loop: exit 1" "1" "$RC"
check "loop: nothing on stdout" "" "$OUT"
check "loop: names a possible loop on stderr" "yes" \
    "$([[ "$ERR" == *"symlink loop"* ]] && echo yes || echo no)"

echo
echo "Results: $PASS passed, $FAIL failed"
[[ "$FAIL" -eq 0 ]]
