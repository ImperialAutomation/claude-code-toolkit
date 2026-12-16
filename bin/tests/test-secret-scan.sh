#!/bin/bash
# Tests for secret-scan.sh path arguments, the ripgrep requirement and a
# failing ripgrep.
#
# Usage:
#   bin/tests/test-secret-scan.sh
#
# Runs the real scanner (ripgrep included) on throwaway trees with planted fake
# secrets. The fake values are assembled at runtime so this file itself does
# not match a secret pattern for gitleaks or for the scanner.

set -uo pipefail

SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
SCRIPT="${SCRIPT_UNDER_TEST:-$SCRIPT_DIR/../secret-scan.sh}"

if [[ ! -f "$SCRIPT" ]]; then
    echo "script not found: $SCRIPT" >&2
    exit 1
fi

T=$(mktemp -d)
# Case 9 makes a directory mode 000; restore it first so an interrupted run
# still removes the whole tree.
trap 'chmod -R u+rwx "$T" 2>/dev/null; rm -rf "$T"' EXIT
PASS=0; FAIL=0

check() { # name expected actual
    if [[ "$2" == "$3" ]]; then echo "  PASS: $1"; PASS=$((PASS+1))
    else echo "  FAIL: $1 (expected '$2', got '$3')"; FAIL=$((FAIL+1)); fi
}
contains() { case "$1" in *"$2"*) echo yes ;; *) echo no ;; esac; }

# Runs before the ripgrep guard below: this case needs no rg at all.
# An empty PATH models "not installed" exactly; bash is called by absolute path.
echo "== 0. ripgrep missing: exit 2, no verdict =="
BASH_BIN=$(command -v bash)
mkdir -p "$T/nobin" "$T/norg"
printf 'def add(a, b):\n    return a + b\n' > "$T/norg/util.py"
# One run; stderr goes to a file so all three checks judge the same invocation.
OUT=$(env PATH="$T/nobin" "$BASH_BIN" "$SCRIPT" "$T/norg" 2>"$T/norg.err"); RC=$?
ERR=$(<"$T/norg.err")
check "missing rg exits 2" "2" "$RC"
check "message names ripgrep" "yes" "$(contains "$ERR" "ripgrep")"
check "no Result: line" "no" "$(contains "$OUT$ERR" "Result:")"

# The scanner shells out to ripgrep. Without it every scan comes back empty,
# so the "finds the planted key" checks would fail for the wrong reason.
if ! command -v rg >/dev/null 2>&1; then
    echo "ripgrep (rg) not on PATH: secret-scan.sh cannot scan without it" >&2
    exit 1
fi

FAKE_KEY="sk_""live_""abcdefghijklmnop1234"

# clean/ holds nothing; dirty/ and the loose file hold a planted payment key.
mkdir -p "$T/clean" "$T/dirty"
printf 'def add(a, b):\n    return a + b\n' > "$T/clean/util.py"
printf 'STRIPE = "%s"\n' "$FAKE_KEY" > "$T/dirty/billing.py"
printf 'STRIPE = "%s"\n' "$FAKE_KEY" > "$T/loose.py"

run() { bash "$SCRIPT" "$@" 2>&1; }
status() { bash "$SCRIPT" "$@" >/dev/null 2>&1; echo $?; }

echo "== 1. one clean directory: unchanged behaviour =="
OUT=$(run "$T/clean")
check "clean dir exits 0" "0" "$(status "$T/clean")"
check "clean dir reports CLEAN" "yes" "$(contains "$OUT" "Result: CLEAN")"
check "no argument scans . (exit 0 in clean cwd)" "0" \
    "$(cd "$T/clean" && bash "$SCRIPT" >/dev/null 2>&1; echo $?)"

echo "== 2. two directories: the second one is scanned too =="
OUT=$(run "$T/clean" "$T/dirty")
check "two dirs exit 1" "1" "$(status "$T/clean" "$T/dirty")"
check "finding from second dir reported" "yes" "$(contains "$OUT" "billing.py")"
check "header names the second dir" "yes" "$(contains "$OUT" "$T/dirty")"

echo "== 3. a file path as the only argument is scanned =="
OUT=$(run "$T/loose.py")
check "file arg exits 1" "1" "$(status "$T/loose.py")"
check "finding names the file" "yes" "$(contains "$OUT" "loose.py:1:")"
check "no cd error" "no" "$(contains "$OUT" "cd:")"

echo "== 4. a file and a directory together =="
OUT=$(run "$T/loose.py" "$T/dirty")
check "mixed exits 1" "1" "$(status "$T/loose.py" "$T/dirty")"
check "file finding present" "yes" "$(contains "$OUT" "loose.py:1:")"
check "dir finding present" "yes" "$(contains "$OUT" "billing.py:1:")"

echo "== 5. a missing path exits 2 before scanning =="
OUT=$(run "$T/clean" "$T/nope")
check "missing path exits 2" "2" "$(status "$T/clean" "$T/nope")"
check "message names the path" "yes" "$(contains "$OUT" "$T/nope")"
check "no cd error" "no" "$(contains "$OUT" "cd:")"
check "no scan ran" "no" "$(contains "$OUT" "Result:")"

# A stub rg first on PATH models an rg that is installed but cannot scan
# (broken shim, wrong binary, unreadable subdirectory). The rest of PATH stays,
# so grep, wc and git still resolve.
# The stub's output lines live in side files, so no argument is interpolated
# into the stub's source.
make_rg_stub() { # dir exit-code stdout-line stderr-line
    mkdir -p "$1"
    [[ -n "$3" ]] && printf '%s\n' "$3" > "$1/stdout"
    [[ -n "$4" ]] && printf '%s\n' "$4" > "$1/stderr"
    printf '#!/bin/sh\nd=$(dirname "$0")\n[ -f "$d/stdout" ] && cat "$d/stdout"\n[ -f "$d/stderr" ] && cat "$d/stderr" >&2\nexit %d\n' \
        "$2" > "$1/rg"
    chmod +x "$1/rg"
}

echo "== 6. rg on PATH that exits 2: exit 2, rg's stderr shown, no verdict =="
make_rg_stub "$T/rg2" 2 "" "rg-stub: no version selected"
OUT=$(PATH="$T/rg2:$PATH" bash "$SCRIPT" "$T/clean" 2>"$T/rg2.err"); RC=$?
ERR=$(<"$T/rg2.err")
check "failing rg exits 2" "2" "$RC"
check "message names ripgrep" "yes" "$(contains "$ERR" "ripgrep")"
check "rg's stderr is passed through" "yes" "$(contains "$ERR" "rg-stub: no version selected")"
check "no Result: line" "no" "$(contains "$OUT$ERR" "Result:")"

echo "== 7. rg exits 2 with partial matches: still no verdict =="
make_rg_stub "$T/rgpart" 2 "$T/clean/util.py:1:x" "rg-stub: Permission denied"
OUT=$(PATH="$T/rgpart:$PATH" bash "$SCRIPT" "$T/clean" 2>"$T/rgpart.err"); RC=$?
ERR=$(<"$T/rgpart.err")
check "partial rg failure exits 2" "2" "$RC"
check "rg's stderr is passed through" "yes" "$(contains "$ERR" "rg-stub: Permission denied")"
check "partial match not printed" "no" "$(contains "$OUT" "util.py:1:x")"
check "no Result: line" "no" "$(contains "$OUT$ERR" "Result:")"

echo "== 8. rg exits 1 (no match) for every pattern: CLEAN, exit 0 =="
make_rg_stub "$T/rg1" 1 "" ""
OUT=$(PATH="$T/rg1:$PATH" bash "$SCRIPT" "$T/clean" 2>&1); RC=$?
check "no-match rg exits 0" "0" "$RC"
check "no-match rg reports CLEAN" "yes" "$(contains "$OUT" "Result: CLEAN")"

echo "== 9. real rg on an unreadable subdirectory: exit 2, no verdict =="
# root, or a user with CAP_DAC_READ_SEARCH/CAP_DAC_OVERRIDE, reads a mode-000
# directory anyway, so the case is probed rather than decided from the uid.
mkdir -p "$T/locked/sub"
printf 'x = 1\n' > "$T/locked/sub/a.py"
chmod 000 "$T/locked/sub"
if ls "$T/locked/sub" >/dev/null 2>&1; then
    echo "  SKIP: a mode-000 directory is still readable for this user"
    chmod 755 "$T/locked/sub"
else
    OUT=$(bash "$SCRIPT" "$T/locked" 2>"$T/locked.err"); RC=$?
    ERR=$(<"$T/locked.err")
    chmod 755 "$T/locked/sub"
    check "unreadable subdir exits 2" "2" "$RC"
    check "rg's permission error is passed through" "yes" "$(contains "$ERR" "Permission denied")"
    check "no Result: line" "no" "$(contains "$OUT$ERR" "Result:")"
fi

echo "== 10. mktemp fails: exit 2, not the findings code 1 =="
OUT=$(TMPDIR="$T/no-such-tmpdir" bash "$SCRIPT" "$T/clean" 2>"$T/mktemp.err"); RC=$?
ERR=$(<"$T/mktemp.err")
check "failing mktemp exits 2" "2" "$RC"
check "message says cannot scan" "yes" "$(contains "$ERR" "cannot scan")"
check "message names the temporary file" "yes" "$(contains "$ERR" "temporary file")"
check "no Result: line" "no" "$(contains "$OUT$ERR" "Result:")"

echo "== 11. rg stderr longer than the cap: first lines shown, rest counted =="
make_rg_stub "$T/rgmany" 2 "" "$(printf 'rg-stub: denied %d\n' $(seq 1 25))"
OUT=$(PATH="$T/rgmany:$PATH" bash "$SCRIPT" "$T/clean" 2>"$T/rgmany.err"); RC=$?
ERR=$(<"$T/rgmany.err")
check "long rg stderr exits 2" "2" "$RC"
check "first stderr line shown" "yes" "$(contains "$ERR" "rg-stub: denied 1")"
check "line past the cap not shown" "no" "$(contains "$ERR" "rg-stub: denied 21")"
check "omitted lines counted" "yes" "$(contains "$ERR" "5 more line(s)")"

echo
echo "PASS: $PASS  FAIL: $FAIL"
[[ $FAIL -eq 0 ]]
