#!/bin/bash
# Tests for git-resolve-worktree.sh.
#
# Usage:
#   bin/tests/test-git-resolve-worktree.sh
#
# Runs against a throwaway repository with REAL linked worktrees. The thing
# under test is how the script reads `git worktree list` and narrows it down, so
# stubbing git would test the stub. Every case below builds its own trees and
# removes them on exit.

set -uo pipefail

SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
SCRIPT="${SCRIPT_UNDER_TEST:-$SCRIPT_DIR/../git-resolve-worktree.sh}"

if [[ ! -f "$SCRIPT" ]]; then
    echo "script not found: $SCRIPT" >&2
    exit 1
fi

PASS=0; FAIL=0

check() { # name expected actual
    if [[ "$2" == "$3" ]]; then echo "  PASS: $1"; PASS=$((PASS+1))
    else echo "  FAIL: $1 (expected '$2', got '$3')"; FAIL=$((FAIL+1)); fi
}

# --- a real repository with real linked worktrees ----------------------------
# Layout mirrors how these are used in practice: a main tree on `main`, plus two
# sibling trees named after the developer slot, each checked out on an issue
# branch following the `issue-<nr>-<slug>` convention.
#
#   <T>/billing-api        main
#   <T>/billing-api-dev1   issue-77-invoice-rounding
#   <T>/billing-api-dev2   issue-108-vat-export
#
# Issue numbers 77 and 108 are deliberate: 7 is a prefix of 77, and 10 a prefix
# of 108, so a resolver matching without the trailing dash picks the wrong tree.
T=$(mktemp -d)
trap 'rm -rf "$T"' EXIT

MAIN="$T/billing-api"
DEV1="$T/billing-api-dev1"
DEV2="$T/billing-api-dev2"

git init -q -b main "$MAIN"
git -C "$MAIN" config user.email "dev@example.com"
git -C "$MAIN" config user.name "Test Developer"
git -C "$MAIN" commit -q --allow-empty -m "initial commit"

git -C "$MAIN" worktree add -q -b issue-77-invoice-rounding "$DEV1" >/dev/null 2>&1
git -C "$MAIN" worktree add -q -b issue-108-vat-export "$DEV2" >/dev/null 2>&1

# An unrelated repository, to prove a path outside this repo is refused rather
# than accepted just because it happens to be a valid git worktree somewhere.
OTHER="$T/unrelated-project"
git init -q -b main "$OTHER"
git -C "$OTHER" config user.email "dev@example.com"
git -C "$OTHER" config user.name "Test Developer"
git -C "$OTHER" commit -q --allow-empty -m "initial commit"

# Run from a given directory: the script's default is "where I am", so the
# working directory is an input, not incidental setup.
run() { # cwd [args...]
    local cwd="$1"; shift
    (cd "$cwd" && bash "$SCRIPT" "$@")
}

echo "== 1. no argument resolves to the worktree the caller is in =="
check "from the main tree" "$MAIN" "$(run "$MAIN")"
check "from a linked tree" "$DEV1" "$(run "$DEV1")"
check "exit 0 without argument" "0" "$(run "$MAIN" >/dev/null 2>&1; echo $?)"
# A subdirectory must resolve to the tree ROOT — the path is handed to
# `git -C` and to absolute Read/Edit paths, so the root is the only useful answer.
mkdir -p "$DEV1/src/billing"
check "from a subdirectory" "$DEV1" "$(run "$DEV1/src/billing")"
# Outside any repository there is nothing to resolve, and guessing would be the
# exact silent fallback this script exists to prevent.
check "outside a repository exits non-zero" "1" "$(run "$T" >/dev/null 2>&1; echo $?)"

echo "== 2. --issue picks the worktree whose branch is issue-<nr>-<slug> =="
check "matches its own tree" "$DEV1" "$(run "$MAIN" --issue 77)"
check "matches the other tree" "$DEV2" "$(run "$MAIN" --issue 108)"
check "--issue=N spelling" "$DEV2" "$(run "$MAIN" --issue=108)"
# The pattern must end at the dash. Without it `7` matches `issue-77-*` and the
# work lands one tree over, which is precisely the silent failure this prevents.
# An unmatched --issue falls back to the caller's tree (section 3c), so what
# matters here is that it never resolves to the wrong SIBLING.
check "7 does not match issue-77" "$MAIN" "$(run "$MAIN" --issue 7)"
check "10 does not match issue-108" "$MAIN" "$(run "$MAIN" --issue 10)"
check "7 from a linked tree stays there" "$DEV2" "$(run "$DEV2" --issue 7)"
# Resolving from inside a linked tree must still obey --issue, otherwise an
# agent already sitting in dev1 would silently keep working there.
check "--issue wins over the caller's tree" "$DEV2" "$(run "$DEV1" --issue 108)"
check "--issue without a value exits 2" "2" "$(run "$MAIN" --issue >/dev/null 2>&1; echo $?)"

echo "== 3. a hint is a case-insensitive substring of a worktree path =="
check "unique substring" "$DEV1" "$(run "$MAIN" dev1)"
check "uppercase hint" "$DEV2" "$(run "$MAIN" DEV2)"
check "mixed case hint" "$DEV1" "$(run "$MAIN" Dev1)"
check "hint exit 0" "0" "$(run "$MAIN" dev1 >/dev/null 2>&1; echo $?)"
check "no such hint exits non-zero" "1" "$(run "$MAIN" nope >/dev/null 2>&1; echo $?)"
# An absolute path is the escape hatch when no short hint is unique, but it is
# validated rather than trusted: a typo must fail loudly, not point somewhere.
check "absolute path passes through" "$DEV2" "$(run "$MAIN" "$DEV2")"
check "trailing slash tolerated" "$DEV2" "$(run "$MAIN" "$DEV2/")"
check "subdirectory of a worktree resolves to its root" "$DEV1" "$(run "$MAIN" "$DEV1/src/billing")"
# A worktree of a DIFFERENT repository is a valid worktree, just not one of
# ours. Accepting it would commit this session's work into an unrelated project.
check "another repo's worktree is refused" "1" "$(run "$MAIN" "$OTHER" >/dev/null 2>&1; echo $?)"
check "nonexistent absolute path exits non-zero" "1" \
    "$(run "$MAIN" "$T/billing-api-dev9" >/dev/null 2>&1; echo $?)"
# An explicit hint decides; --issue is only the fallback for when none was given.
check "hint wins over --issue" "$DEV1" "$(run "$MAIN" --issue 108 dev1)"

echo "== 3b. an exact name beats a substring of its own siblings =="
# The main tree's name is a prefix of every sibling's ("billing-api" is inside
# "billing-api-dev1"), so a plain substring search finds the parent AND all its
# children. Typing the exact name of a worktree must therefore mean THAT tree,
# not "these three are all candidates" — otherwise naming the main tree is
# impossible without typing an absolute path, which is the thing hints exist to
# avoid. This is how tab-completion and package managers already behave.
check "exact basename wins over its children" "$MAIN" "$(run "$MAIN" billing-api)"
check "exact basename exits 0" "0" "$(run "$MAIN" billing-api >/dev/null 2>&1; echo $?)"
check "exact basename from another tree" "$MAIN" "$(run "$DEV1" billing-api)"
check "exact match is case-insensitive too" "$MAIN" "$(run "$DEV1" BILLING-API)"
# A child's exact name still resolves to the child — the rule is "exact wins",
# not "the parent always wins".
check "exact child name still wins" "$DEV1" "$(run "$MAIN" billing-api-dev1)"
# A full path is exact too, and must not be defeated by a longer sibling path.
check "exact full path wins" "$MAIN" "$(run "$DEV1" "$MAIN")"
# Without an exact hit, ambiguity still stands (see section 4).
check "partial hint stays ambiguous" "1" "$(run "$MAIN" billing- >/dev/null 2>&1; echo $?)"

echo "== 3c. failed --issue detection falls back to the caller's tree =="
# --issue is a DETECTION attempt the skill always makes, not something the user
# typed. When no worktree is on that branch — new work, before the branch exists
# — the honest answer is "the tree you are in", exactly as with no argument at
# all. Failing here strands the caller with no path, and whatever picks up the
# pieces is guessing, which is what this script exists to prevent.
check "unmatched --issue yields the caller's tree" "$MAIN" "$(run "$MAIN" --issue 4242)"

echo "== git redirect at another repository =="
# An exported GIT_DIR/GIT_COMMON_DIR/GIT_WORK_TREE must not make the script
# describe that repository instead of the one the caller stands in (#372).
redirected() { # cwd [args...]
    local cwd="$1"; shift
    (cd "$cwd" && GIT_DIR="$OTHER/.git" GIT_COMMON_DIR="$OTHER/.git" GIT_WORK_TREE="$OTHER" \
        bash "$SCRIPT" "$@")
}
check "redirect: no argument resolves to the caller's tree" "$DEV1" "$(redirected "$DEV1")"
check "redirect: --issue matches the caller's repository" "$DEV2" "$(redirected "$MAIN" --issue 108)"
check "redirect: the other repository is still refused" "1" \
    "$(redirected "$MAIN" "$OTHER" >/dev/null 2>&1; echo $?)"
check "unmatched --issue exits 0" "0" "$(run "$MAIN" --issue 4242 >/dev/null 2>&1; echo $?)"
check "unmatched --issue from a linked tree" "$DEV1" "$(run "$DEV1" --issue 4242)"
# A hint the user typed is different: that is an explicit instruction, so a miss
# stays an error rather than quietly becoming "never mind, stay here".
check "unmatched hint is still an error" "1" "$(run "$MAIN" --issue 4242 nope >/dev/null 2>&1; echo $?)"
# Detection must still win when it does match.
check "matched --issue still wins" "$DEV1" "$(run "$MAIN" --issue 77)"

echo "== 4. ambiguity is refused, never resolved by picking one =="
# 'dev' matches both dev1 and dev2. Picking either would be a coin flip whose
# loss is a commit in a tree the user never opened.
check "ambiguous hint exits non-zero" "1" "$(run "$MAIN" dev >/dev/null 2>&1; echo $?)"
check "ambiguous hint prints nothing on stdout" "" "$(run "$MAIN" dev 2>/dev/null)"
AMBIG=$(run "$MAIN" dev 2>&1 >/dev/null)
check "names both candidates" "2" "$(grep -c 'billing-api-dev[12]' <<< "$AMBIG")"
# Path alone does not distinguish the two; the branch is what tells the user
# which tree holds the work they mean.
check "shows the first branch" "yes" \
    "$(case "$AMBIG" in *issue-77-invoice-rounding*) echo yes ;; *) echo no ;; esac)"
check "shows the second branch" "yes" \
    "$(case "$AMBIG" in *issue-108-vat-export*) echo yes ;; *) echo no ;; esac)"
# A substring matching every worktree is the other shape of the same mistake.
# 'billing-' looks specific but matches all three, and is nobody's exact name.
check "repo-wide substring is ambiguous too" "1" \
    "$(run "$MAIN" billing- >/dev/null 2>&1; echo $?)"
# A failed resolve must leave nothing on stdout for `$(...)` to capture, or the
# caller silently proceeds with an empty path that `git -C ''` reads as cwd.
check "no match prints nothing on stdout" "" "$(run "$MAIN" nope 2>/dev/null)"
# An unmatched --issue is NOT a failure (section 3c), so it is deliberately not
# asserted here. A hint the user typed still is.
check "ambiguous hint prints nothing again" "" "$(run "$MAIN" billing- 2>/dev/null)"
# The no-match message must still show where the caller could go instead.
NOMATCH=$(run "$MAIN" nope 2>&1 >/dev/null)
check "no match lists known worktrees" "3" "$(grep -c 'billing-api' <<< "$NOMATCH")"

echo "== 5. argument validation =="
check "two hints exit 2" "2" "$(run "$MAIN" dev1 dev2 >/dev/null 2>&1; echo $?)"
check "unknown option exits 2" "2" "$(run "$MAIN" --nope >/dev/null 2>&1; echo $?)"
check "usage goes to stderr" "yes" \
    "$(case "$(run "$MAIN" --nope 2>&1 >/dev/null)" in *usage*) echo yes ;; *) echo no ;; esac)"

echo "== 6. --create builds toolkit work beside the live checkout =="
# The live checkout is the tree ~/.claude/bin points into: whatever branch it is
# on runs in every session. --create must never put a feature branch there, and
# must change nothing at all in any other repository.
#
#   <T>/origin.git            bare remote, main
#   <T>/toolkit               main worktree, live via <T>/home/.claude/bin
#   <T>/toolkit-158           created by --create on issue-158-<slug>
TK="$T/toolkit"
git init -q --bare -b main "$T/origin.git"
git init -q -b main "$TK"
git -C "$TK" config user.email "dev@example.com"
git -C "$TK" config user.name "Test Developer"
mkdir -p "$TK/bin"
touch "$TK/bin/tool.sh"
git -C "$TK" add bin/tool.sh
git -C "$TK" commit -q -m "initial commit"
git -C "$TK" remote add origin "$T/origin.git"
git -C "$TK" push -q -u origin main 2>/dev/null
# origin/main moves ahead of the local main: the new branch must start from the
# remote, which is what review merged, not from whatever main happens to hold.
git -C "$TK" commit -q --allow-empty -m "remote-only commit"
git -C "$TK" push -q origin main 2>/dev/null
git -C "$TK" reset -q --hard HEAD~1
REMOTE_TIP=$(git -C "$TK" rev-parse origin/main)

LIVE_HOME="$T/home"
mkdir -p "$LIVE_HOME/.claude"
ln -s "$TK/bin" "$LIVE_HOME/.claude/bin"
PLAIN_HOME="$T/plain-home"
mkdir -p "$PLAIN_HOME/.claude/bin"

run_home() { # home cwd [args...]
    local home="$1" cwd="$2"; shift 2
    (cd "$cwd" && HOME="$home" bash "$SCRIPT" "$@")
}

check "creates the sibling worktree" "$T/toolkit-158" \
    "$(run_home "$LIVE_HOME" "$TK" --issue 158 --create live-guard 2>/dev/null)"
check "sibling is on issue-158-<slug>" "issue-158-live-guard" \
    "$(git -C "$T/toolkit-158" branch --show-current 2>/dev/null)"
check "sibling starts at origin/main" "$REMOTE_TIP" \
    "$(git -C "$T/toolkit-158" rev-parse HEAD 2>/dev/null)"
check "live checkout stays on main" "main" "$(git -C "$TK" branch --show-current)"
# A second run is how resumed work starts: it must find the tree, not fail on
# an existing branch or path, and not create a second one.
check "second run reuses the worktree" "$T/toolkit-158" \
    "$(run_home "$LIVE_HOME" "$TK" --issue 158 --create live-guard 2>/dev/null)"
check "second run with another slug still reuses it" "$T/toolkit-158" \
    "$(run_home "$LIVE_HOME" "$TK" --issue 158 --create other-words 2>/dev/null)"
check "still exactly two worktrees" "2" "$(git -C "$TK" worktree list | grep -c .)"
# A sibling path already holding a worktree of this repo on another branch is
# reused too: the path is the convention, the branch is the caller's business.
git -C "$TK" worktree add -q --detach "$T/toolkit-159" >/dev/null 2>&1
check "existing sibling path is reused" "$T/toolkit-159" \
    "$(run_home "$LIVE_HOME" "$TK" --issue 159 --create x 2>/dev/null)"
# A sibling path that is something else must not be overwritten or adopted.
mkdir -p "$T/toolkit-160"
check "foreign directory at the sibling path is refused" "1" \
    "$(run_home "$LIVE_HOME" "$TK" --issue 160 --create x >/dev/null 2>&1; echo $?)"
check "refusal prints nothing on stdout" "" \
    "$(run_home "$LIVE_HOME" "$TK" --issue 160 --create x 2>/dev/null)"
# Without an issue number there is no branch to create.
check "--create without --issue in the live checkout exits 1" "1" \
    "$(run_home "$LIVE_HOME" "$TK" --create x >/dev/null 2>&1; echo $?)"
check "--create without a slug exits 2" "2" \
    "$(run_home "$LIVE_HOME" "$TK" --issue 161 --create >/dev/null 2>&1; echo $?)"
# From inside a linked toolkit worktree nothing is live, so nothing is created.
check "from a linked toolkit worktree it stays there" "$T/toolkit-158" \
    "$(run_home "$LIVE_HOME" "$T/toolkit-158" --issue 4242 --create x 2>/dev/null)"
# An explicit hint naming the live checkout is still the live checkout.
check "a hint naming the live checkout still creates" "$T/toolkit-162" \
    "$(run_home "$LIVE_HOME" "$T/toolkit-158" --issue 162 --create y toolkit 2>/dev/null)"

# Any other repository: --create changes nothing, output and status identical.
for args in "" "--issue 77" "--issue 4242" "dev1" "nope" "dev"; do
    # shellcheck disable=SC2086
    without=$(run_home "$LIVE_HOME" "$MAIN" $args 2>&1; echo "exit $?")
    # shellcheck disable=SC2086
    with=$(run_home "$LIVE_HOME" "$MAIN" $args --create x 2>&1; echo "exit $?")
    check "non-toolkit repo, '$args': --create is a no-op" "$without" "$with"
done
check "non-toolkit repo: no worktree created" "3" "$(git -C "$MAIN" worktree list | grep -c .)"
# ~/.claude/bin not a symlink: nothing is live, the toolkit is just a repo.
check "no symlink: --create is a no-op" "$TK" \
    "$(run_home "$PLAIN_HOME" "$TK" --issue 163 --create z 2>/dev/null)"
check "no symlink: nothing created" "no" \
    "$([[ -e "$T/toolkit-163" ]] && echo yes || echo no)"

echo
echo "PASS: $PASS  FAIL: $FAIL"
[[ $FAIL -eq 0 ]]
