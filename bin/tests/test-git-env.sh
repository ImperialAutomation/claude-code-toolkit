#!/bin/bash
# Tests for bin/lib/git-env.sh.
#
# Usage:
#   bin/tests/test-git-env.sh
#
# Exports every variable git_env_isolate must clear, calls it in a subshell and
# checks the environment a child process then sees.

set -uo pipefail

SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
LIB="${LIB_UNDER_TEST:-$SCRIPT_DIR/../lib/git-env.sh}"

if [[ ! -f "$LIB" ]]; then
    echo "library not found: $LIB" >&2
    exit 1
fi

PASS=0; FAIL=0
check() { # name expected actual
    if [[ "$2" == "$3" ]]; then echo "  PASS: $1"; PASS=$((PASS+1))
    else echo "  FAIL: $1 (expected '$2', got '$3')"; FAIL=$((FAIL+1)); fi
}

# The variables named by git itself, plus the two discovery controls, each
# once (a later git may list a discovery control itself).
mapfile -t LOCAL_VARS < <(git rev-parse --local-env-vars)
mapfile -t EXPECTED < <(printf '%s\n' "${LOCAL_VARS[@]}" \
    GIT_CEILING_DIRECTORIES GIT_DISCOVERY_ACROSS_FILESYSTEM | sort -u)

# Export each with a marker value; print the ones a child still sees.
leftover() { # [PATH override]
    local v assigns=()
    for v in "${EXPECTED[@]}"; do assigns+=("$v=/redirected"); done
    # Builtins only in the child: with PATH overridden, no external tool runs.
    # shellcheck disable=SC2016 # expanded by the child, not here
    env "${assigns[@]}" ${1:+"PATH=$1"} "$BASH" -c '
        . "$1"; shift
        git_env_isolate; echo "status $?"
        for v in "$@"; do [[ -n "${!v+set}" ]] && echo "$v"; done
        true' _ "$LIB" "${EXPECTED[@]}"
}

echo "== git_env_isolate =="
check "git names GIT_COMMON_DIR as repository-local" "yes" \
    "$(printf '%s\n' "${LOCAL_VARS[@]}" | grep -qx GIT_COMMON_DIR && echo yes || echo no)"
OUT=$(leftover)
check "succeeds" "status 0" "$(head -1 <<<"$OUT")"
check "no redirecting variable survives" "" "$(tail -n +2 <<<"$OUT")"

# Without git on PATH it fails and leaves the environment as it was.
EMPTY=$(mktemp -d); trap 'rm -rf "$EMPTY"' EXIT
OUT=$(leftover "$EMPTY")
check "fails without git" "status 1" "$(head -1 <<<"$OUT")"
check "changes nothing without git" "${#EXPECTED[@]}" "$(tail -n +2 <<<"$OUT" | grep -c .)"

# The caller's IFS does not change which names are cleared.
# shellcheck disable=SC2016 # expanded by the child, not here
OUT=$(env GIT_COMMON_DIR=/redirected "$BASH" -c '
    . "$1"; IFS=:
    git_env_isolate; echo "status $? ${GIT_COMMON_DIR-unset}"' _ "$LIB")
check "clears under a caller IFS without newline" "status 0 unset" "$OUT"

# A readonly variable fails it, so the guarded git call does not run.
# shellcheck disable=SC2016 # expanded by the child, not here
OUT=$(env GIT_DIR=/redirected "$BASH" -c '
    . "$1"; readonly GIT_DIR
    git_env_isolate; echo "status $?"' _ "$LIB")
check "a readonly variable fails it" "status 1" "$OUT"

# git_env_load asks git once: with git gone afterwards, isolation still works.
# shellcheck disable=SC2016 # expanded by the child, not here
OUT=$(env GIT_COMMON_DIR=/redirected "$BASH" -c '
    . "$1"; git_env_load; PATH=$2
    git_env_isolate; echo "status $? ${GIT_COMMON_DIR-unset}"' _ "$LIB" "$EMPTY")
check "reuses the list git_env_load read" "status 0 unset" "$OUT"

echo "== git_env_isolate --keep-config =="
# Only the configuration names survive; every redirect is still cleared.
# shellcheck disable=SC2016 # expanded by the child, not here
OUT=$(env GIT_COMMON_DIR=/redirected GIT_INDEX_FILE=/redirected GIT_CONFIG_COUNT=1 \
    GIT_CONFIG_KEY_0=user.name GIT_CONFIG_VALUE_0=kept GIT_CONFIG_PARAMETERS="'a.b=c'" "$BASH" -c '
    . "$1"
    git_env_isolate --keep-config; echo "status $? ${GIT_COMMON_DIR-unset} ${GIT_INDEX_FILE-unset}"
    echo "${GIT_CONFIG_COUNT-unset} ${GIT_CONFIG_PARAMETERS-unset} $(git config user.name)"' _ "$LIB")
check "--keep-config clears the redirect set" "status 0 unset unset" "$(head -1 <<<"$OUT")"
check "--keep-config keeps the caller's git config" "1 'a.b=c' kept" "$(tail -n +2 <<<"$OUT")"

# Without it the configuration names go too.
# shellcheck disable=SC2016 # expanded by the child, not here
OUT=$(env GIT_CONFIG_COUNT=1 GIT_CONFIG_PARAMETERS="'a.b=c'" "$BASH" -c '
    . "$1"; git_env_isolate; echo "${GIT_CONFIG_COUNT-unset} ${GIT_CONFIG_PARAMETERS-unset}"' _ "$LIB")
check "without --keep-config the git config goes too" "unset unset" "$OUT"

# Only the named configuration variables are kept: another listed name that
# starts with GIT_CONFIG (a later git may add one) is cleared.
# shellcheck disable=SC2016 # expanded by the child, not here
OUT=$(env GIT_CONFIG_FUTURE=/redirected GIT_CONFIG_COUNT=0 "$BASH" -c '
    . "$1"; GIT_ENV_NAMES=(GIT_CONFIG_FUTURE GIT_CONFIG_COUNT)
    git_env_isolate --keep-config; echo "status $? ${GIT_CONFIG_FUTURE-unset} ${GIT_CONFIG_COUNT-unset}"' _ "$LIB")
check "--keep-config keeps only the named config variables" "status 0 unset 0" "$OUT"

# The caller's IFS does not decide which names are kept.
# shellcheck disable=SC2016 # expanded by the child, not here
OUT=$(env GIT_COMMON_DIR=/redirected GIT_CONFIG_COUNT=0 "$BASH" -c '
    . "$1"; IFS=""
    git_env_isolate --keep-config; echo "status $? ${GIT_COMMON_DIR-unset} ${GIT_CONFIG_COUNT-unset}"' _ "$LIB")
check "--keep-config keeps the config names under an empty IFS" "status 0 unset 0" "$OUT"

# An unknown argument fails it and clears nothing, so a typo is not silent.
# shellcheck disable=SC2016 # expanded by the child, not here
OUT=$(env GIT_COMMON_DIR=/redirected GIT_CONFIG_COUNT=0 "$BASH" -c '
    . "$1"
    git_env_isolate --keep-configs 2>/dev/null; echo "status $? ${GIT_COMMON_DIR-unset} ${GIT_CONFIG_COUNT-unset}"' _ "$LIB")
check "an unknown argument fails and changes nothing" "status 1 /redirected 0" "$OUT"

echo "== unset hygiene =="
# A shell function named like a git variable survives; only the variable goes.
# shellcheck disable=SC2016 # expanded by the child, not here
OUT=$(env -u GIT_DIR "$BASH" -c '
    . "$1"; GIT_DIR() { :; }
    git_env_isolate; echo "status $? $(type -t GIT_DIR)"' _ "$LIB")
check "a same-named shell function survives" "status 0 function" "$OUT"

# A readonly name fails it, but the others are still cleared.
# shellcheck disable=SC2016 # expanded by the child, not here
OUT=$(env GIT_DIR=/redirected GIT_COMMON_DIR=/redirected "$BASH" -c '
    . "$1"; readonly GIT_DIR
    git_env_isolate; echo "status $? ${GIT_COMMON_DIR-unset}"' _ "$LIB")
check "a readonly name leaves the others cleared" "status 1 unset" "$OUT"

echo
echo "Results: $PASS passed, $FAIL failed"
[[ "$FAIL" -eq 0 ]]
