#!/usr/bin/env bash
# Standalone tests for hook-block-foreign-worktree-git.sh.
#
# Builds a throwaway repository with a linked worktree plus an unrelated repo,
# then feeds the hook a set of commands and checks its exit code:
#   0 = allow, 2 = block.
#
# Usage: bin/test-hook-block-foreign-worktree-git.sh
set -uo pipefail

HOOK="$(dirname "$(readlink -f "$0")")/hook-block-foreign-worktree-git.sh"
BASE=$(mktemp -d)
trap 'rm -rf "$BASE"' EXIT

# Two worktrees of one repository, plus a separate repository that merely looks
# similar — the hook must treat the sibling as dangerous and the stranger as not.
git init -q "$BASE/main"
cd "$BASE/main"
git config user.email test@example.com
git config user.name test
echo hi > f.txt
git add f.txt
git commit -qm init
git worktree add -q "$BASE/wt" -b other

git init -q "$BASE/unrelated"
cd "$BASE/unrelated"
git config user.email test@example.com
git config user.name test
echo hi > f.txt
git add f.txt
git commit -qm init

cd "$BASE/main"

fail=0
check() { # want_exit description command
  local want=$1 desc=$2 cmd=$3 got
  printf '{"tool_input":{"command":%s}}' "$(printf '%s' "$cmd" | jq -Rs .)" \
    | "$HOOK" >/dev/null 2>&1
  got=$?
  if [ "$got" = "$want" ]; then
    echo "ok   ($got) $desc"
  else
    echo "FAIL want $want got $got: $desc"
    fail=1
  fi
}

# Blocked: destructive verbs aimed at a sibling worktree of the same repo.
check 2 "checkout -- files in sibling worktree" "git -C $BASE/wt checkout -- f.txt"
check 2 "checkout <ref> -- files in sibling worktree" "git -C $BASE/wt checkout HEAD -- f.txt"
check 2 "checkout -f in sibling worktree"       "git -C $BASE/wt checkout -f"
check 2 "restore in sibling worktree"           "git -C $BASE/wt restore f.txt"
check 2 "reset --hard in sibling worktree"      "git -C $BASE/wt reset --hard"
check 2 "clean -fd in sibling worktree"         "git -C $BASE/wt clean -fd"
check 2 "bare stash in sibling worktree"        "git -C $BASE/wt stash"
check 2 "destructive command later in a chain"  "cd /tmp && git -C $BASE/wt reset --hard"

# --- A long option after `checkout` is not a path separator (#322) ----------
#
# `checkout --no-track -b <branch> <base>` only creates a branch; git refuses a
# path argument next to -b/-B/--orphan/--detach, so it cannot restore files.
check 0 "checkout --no-track -b (implement start)" \
  "git -C $BASE/wt checkout --no-track -b issue-1-x origin/develop"
check 0 "checkout -b ... --no-track (option after -b)" \
  "git -C $BASE/wt checkout -b issue-1-x --no-track origin/develop"
check 0 "checkout --track -b"                   "git -C $BASE/wt checkout --track -b issue-1-x origin/develop"
check 0 "checkout --quiet -B"                   "git -C $BASE/wt checkout --quiet -B issue-1-x origin/develop"
check 0 "checkout --detach"                     "git -C $BASE/wt checkout --detach origin/develop"
check 0 "checkout --orphan"                     "git -C $BASE/wt checkout --orphan x"
check 0 "branch name containing xargs" \
  "git -C $BASE/wt checkout --no-track -b issue-12-fix-xargs-quoting origin/develop"

# Still blocked: everything the whole-line check blocked apart from a lone branch
# start above. Each of these is also blocked by main's hook before #322.
check 2 "branch start followed by another command" \
  "git -C $BASE/wt checkout --no-track -b issue-1-x origin/develop && git -C $BASE/wt status"
check 2 "branch start with a trailing redirection" \
  "git -C $BASE/wt checkout --no-track -b issue-1-x origin/develop 2>&1"
check 2 "--force after a redirection" \
  "git -C $BASE/wt checkout --detach master 2>&1 --force"
check 2 "-f after an input redirection" \
  "git -C $BASE/wt checkout --no-track -b z master </dev/null -f"
check 2 "brace expansion that yields -f" \
  "git -C $BASE/wt checkout --detach {-f,master}"
check 2 "glob that may yield an option" \
  "git -C $BASE/wt checkout --detach *"
check 2 "branch start run by parallel" \
  "parallel git -C $BASE/wt checkout --detach HEAD :::: opts.txt"
check 2 "branch start run by find -exec" \
  "find . -exec git -C $BASE/wt checkout --detach HEAD {} +"
check 2 "branch start with a second line" \
  "git -C $BASE/wt checkout --detach HEAD
git -C $BASE/wt reset --hard"
check 2 "checkout --force"                      "git -C $BASE/wt checkout --force"
check 2 "checkout --quiet -f"                   "git -C $BASE/wt checkout --quiet -f"
check 2 "checkout --quiet <path> (no branch mode)" "git -C $BASE/wt checkout --quiet f.txt"
check 2 "checkout --quiet <ref> -- <path>"      "git -C $BASE/wt checkout --quiet HEAD -- f.txt"
check 2 "checkout --no-track -b with a bare --" \
  "git -C $BASE/wt checkout --no-track -b x origin/develop -- f.txt"
check 2 "checkout --merge -b (option not on the safe list)" \
  "git -C $BASE/wt checkout --merge -b x origin/develop"
check 2 "checkout --detach ."                   "git -C $BASE/wt checkout --detach ."
check 2 "checkout --no-track -b with an expansion" \
  "git -C $BASE/wt checkout --no-track -b \"\$B\" origin/develop"
check 2 "branch start chained with reset --hard" \
  "git -C $BASE/wt checkout --no-track -b x origin/develop && git -C $BASE/wt reset --hard"
check 2 "branch start fed by xargs" \
  "echo f.txt | xargs git -C $BASE/wt checkout --no-track -b x"

# Regressions found in review of the earlier, full parser for #322 (PR #365):
# inputs it allowed while this whole-line check blocks them.
check 2 "xargs appends paths to checkout --" \
  "git -C $BASE/wt ls-files -m | xargs git -C $BASE/wt checkout --"
check 2 "empty alias key before a reset" \
  "git -c alias.=x status; git -C $BASE/wt reset --hard"
check 2 "read-tree --reset"                     "git -C $BASE/wt read-tree --reset HEAD"
check 2 "reset inside a process substitution" \
  "git -C $BASE/wt status > >(git -C $BASE/wt reset --hard)"
check 2 "env -C <wt> git reset --hard"          "env -C $BASE/wt git reset --hard"
check 2 "harmless add chained with reset --hard" \
  "git -C $BASE/wt add x && git -C $BASE/wt reset --hard"
check 2 "global options before reset --hard" \
  "git -C $BASE/wt -c core.x=y --no-pager reset --hard"

# Allowed: read-only stash verbs.
check 0 "stash list is read-only"               "git -C $BASE/wt stash list"
check 0 "stash show is read-only"               "git -C $BASE/wt stash show"
check 0 "stash show by explicit ref"            "git -C $BASE/wt stash show stash@{0}"
check 0 "stash list piped to a reader"          "git -C $BASE/wt stash list | head"

# --- A stash exemption releases only itself (#431) -------------------------
#
# The read-only and restore exemptions used to end the hook for the WHOLE line,
# so a destructive command chained beside them passed. Each of these was allowed
# by the hook before #431. The stack is still empty here.
check 2 "checkout <ref> -- in sibling, then stash list" \
  "git -C $BASE/wt checkout HEAD -- f.txt; git stash list"
check 2 "reset --hard in sibling, then stash list" \
  "git -C $BASE/wt reset --hard; git stash list"
check 2 "reset --hard in sibling, then stash show" \
  "git -C $BASE/wt reset --hard && git -C $BASE/wt stash show"
check 2 "checkout <ref> -- in sibling, then pop (empty stack)" \
  "git -C $BASE/wt checkout HEAD -- f.txt && git -C $BASE/wt stash pop"
check 2 "clean in sibling, then apply (empty stack)" \
  "git -C $BASE/wt clean -fd && git -C $BASE/wt stash apply"
check 2 "restore in sibling, then drop (empty stack)" \
  "git -C $BASE/wt restore f.txt; git -C $BASE/wt stash drop"
check 2 "stash push whose message reads 'stash show'" \
  "git -C $BASE/wt stash push -m \"stash show\""
check 2 "bare stash in sibling, then pop" \
  "git -C $BASE/wt stash; git -C $BASE/wt stash pop"

# --- Restoring a stash raised elsewhere -------------------------------------
#
# refs/stash is ONE stack shared by every worktree of the repository; a linked
# worktree gets no private copy. So a stash raised in one tree is visible — and
# poppable — from all the others, and `pop` applies it to whatever branch the
# caller happens to be on.
#
# The same-tree rule below cannot cover this: at the moment of the pop the target
# and the caller ARE the same tree. What makes it dangerous is the stash's
# ORIGIN, which the entry records as "On <branch>: ...".
#
# Fixture: stash something while on branch `other` in the linked worktree, then
# ask about popping it from `main`, which is on a different branch.
(
  cd "$BASE/wt" || exit 1
  echo changed >> f.txt
  git stash push -q -m "raised-in-wt"
) >/dev/null 2>&1

check 2 "pop a stash raised on another branch"   "git -C $BASE/main stash pop"
check 2 "apply a stash raised on another branch" "git -C $BASE/main stash apply"
check 2 "drop a stash raised on another branch"  "git -C $BASE/main stash drop"
check 2 "pop by explicit ref"                    "git -C $BASE/main stash pop stash@{0}"

# Not over-blocking: from the tree whose branch the stash was raised on, the
# entry is the caller's own and restoring it is ordinary work.
check 0 "pop from the branch it was raised on"   "git -C $BASE/wt stash pop"
check 0 "apply from the branch it was raised on" "git -C $BASE/wt stash apply"
check 0 "pop by explicit ref from its own branch" "git -C $BASE/wt stash pop stash@{0}"
check 0 "list, then pop from its own branch"     "git -C $BASE/wt stash list; git -C $BASE/wt stash pop"

# Still blocked with a same-branch entry on the stack (#431): the restore
# exemption no longer releases a destructive command chained beside it, and a
# `stash list` on the line no longer skips the origin check of a pop.
check 2 "checkout <ref> -- in sibling, then same-branch pop" \
  "git -C $BASE/wt checkout HEAD -- f.txt && git -C $BASE/wt stash pop"
check 2 "reset --hard in sibling, then same-branch apply by ref" \
  "git -C $BASE/wt reset --hard; git -C $BASE/wt stash apply stash@{0}"
check 2 "stash list, then pop of an entry raised elsewhere" \
  "git -C $BASE/main stash list; git -C $BASE/main stash pop"

# Inspecting the shared stack stays free from anywhere — that is how you find out
# whose entry it is before touching it.
check 0 "stash list from the other tree"         "git -C $BASE/main stash list"
check 0 "stash show from the other tree"         "git -C $BASE/main stash show stash@{0}"

# Allowed: out of scope.
check 0 "same tree via explicit -C"             "git -C $BASE/main checkout -- f.txt"
check 0 "no -C target at all"                   "git checkout -- f.txt"
# The natural way to work in another worktree: cd there, then run plain git.
# No -C, so it never reaches the scope check — this is the spelling that keeps
# working when the redundant `cd <wt> && git -C <wt> ...` form gets blocked.
check 0 "cd into worktree, then plain git"      "cd $BASE/wt && git reset --hard"
check 0 "unrelated repository"                  "git -C $BASE/unrelated reset --hard"
check 0 "non-destructive verb"                  "git -C $BASE/wt status"
check 0 "not a git command"                     "ls -la"
check 0 "target path does not exist"            "git -C $BASE/nope reset --hard"

# An empty stack has no origin to compare against, so there is nothing to judge;
# git will report "No stash entries found" itself. Checked in the unrelated repo,
# which never had a stash raised in it.
check 0 "pop with an empty stash stack"        "git -C $BASE/unrelated stash pop"

if [ $fail -eq 0 ]; then
  echo "all tests passed"
else
  echo "some tests failed"
fi
exit $fail
