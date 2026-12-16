#!/bin/bash
# Tests for bin/lib/live-checkout.sh under an exported git redirect.
#
# Usage:
#   bin/tests/test-live-checkout.sh
#
# Builds a toolkit-shaped repo ("tk", the live checkout through a fake
# ~/.claude/bin) with a linked worktree, and an unrelated repo ("other") with
# one of its own. Every lib function is then asked about one repository while
# GIT_COMMON_DIR, GIT_DIR and GIT_INDEX_FILE point at the other: each must
# still describe the repository it is asked about, since every consumer of the
# lib relies on that answer.
#
# Hermetic: $HOME is a temp dir; only git is used.

set -uo pipefail

SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
LIB="${LIB_UNDER_TEST:-$SCRIPT_DIR/../lib/live-checkout.sh}"

if [[ ! -f "$LIB" ]]; then
    echo "library not found: $LIB" >&2
    exit 1
fi

T=$(mktemp -d)
T=$(cd -P "$T" && pwd)
trap 'rm -rf "$T"' EXIT
PASS=0; FAIL=0

check() { # name expected actual
    if [[ "$2" == "$3" ]]; then echo "  PASS: $1"; PASS=$((PASS+1))
    else echo "  FAIL: $1 (expected '$2', got '$3')"; FAIL=$((FAIL+1)); fi
}

export HOME="$T/home"
mkdir -p "$HOME/.claude"
export GIT_CONFIG_NOSYSTEM=1
export GIT_CONFIG_GLOBAL="$HOME/.gitconfig"
# The fixture's own git calls must not follow a redirect of the caller.
# shellcheck source=bin/lib/git-env.sh
. "$SCRIPT_DIR/../lib/git-env.sh"
git_env_isolate || { echo "cannot clear the git environment" >&2; exit 1; }
git config --global user.name test
git config --global user.email test@example.com
git config --global init.defaultBranch main

# make_repo <dir> <origin-head>: a repo with a bin/ dir and origin/HEAD set.
make_repo() {
    mkdir -p "$1/bin"
    touch "$1/bin/keep"
    git -C "$1" init -q
    git -C "$1" add -A
    git -C "$1" commit -qm init
    git -C "$1" update-ref "refs/remotes/origin/$2" HEAD
    git -C "$1" symbolic-ref refs/remotes/origin/HEAD "refs/remotes/origin/$2"
}

TK="$T/tk"
WT="$T/tk-wt"
OTHER="$T/other"
make_repo "$TK" trunk
make_repo "$OTHER" elsewhere
git -C "$TK" worktree add -q -b wt "$WT"
git -C "$OTHER" worktree add -q -b ow "$T/other-wt"
ln -s "$TK/bin" "$HOME/.claude/bin"

# redirected <repo> <code> [args...]: run <code> after sourcing the lib, with
# the redirect set exported at <repo>'s .git. <code> sees [args...] as $1...
redirected() {
    local repo="$1" code="$2"; shift 2
    # shellcheck disable=SC2016 # expanded by the child, not here
    env GIT_COMMON_DIR="$repo/.git" GIT_DIR="$repo/.git" GIT_INDEX_FILE="$repo/.git/index" \
        bash -c '. "$0"; '"$code" "$LIB" "$@"
}

echo "== redirect at another repository =="
check "worktree_list lists the asked repository's worktrees" "$TK|$WT|" \
    "$(redirected "$OTHER" 'worktree_list "$1" | cut -f1 | tr "\n" "|"' "$TK")"
check "main_worktree_root from a linked worktree" "$TK" \
    "$(redirected "$OTHER" 'main_worktree_root "$1"' "$WT")"
check "live_checkout_root names the live checkout" "$TK" \
    "$(redirected "$OTHER" 'live_checkout_root')"
check "is_live_repo holds for the live checkout's linked worktree" "0" \
    "$(redirected "$OTHER" 'is_live_repo "$1"; echo $?' "$WT")"
check "is_live_repo fails for an unrelated repository redirected at the live one" "1" \
    "$(redirected "$TK" 'is_live_repo "$1"; echo $?' "$OTHER")"
check "origin_head_branch reads the asked repository's origin/HEAD" "trunk" \
    "$(redirected "$OTHER" 'origin_head_branch "$1"' "$TK")"
check "live_base_branch reads the asked repository's origin/HEAD" "trunk" \
    "$(redirected "$OTHER" 'live_base_branch "$1"' "$TK")"

echo "== the caller's environment stays =="
check "calling the lib leaves the caller's GIT_COMMON_DIR" "$OTHER/.git" \
    "$(redirected "$OTHER" 'worktree_list "$1" >/dev/null; echo "$GIT_COMMON_DIR"' "$TK")"
# The lib's git calls keep the caller's git configuration (it may carry a
# safe.directory the guarded command relies on as well).
# shellcheck disable=SC2016 # expanded by the child, not here
check "the lib's git calls keep the caller's GIT_CONFIG_*" "kept" \
    "$(env GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=x.y GIT_CONFIG_VALUE_0=kept \
        bash -c '. "$0"; lc_git -C "$1" config x.y' "$LIB" "$TK")"

echo
echo "Results: $PASS passed, $FAIL failed"
[[ "$FAIL" -eq 0 ]]
