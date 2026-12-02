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
check 2 "checkout -f in sibling worktree"       "git -C $BASE/wt checkout -f"
check 2 "restore in sibling worktree"           "git -C $BASE/wt restore f.txt"
check 2 "reset --hard in sibling worktree"      "git -C $BASE/wt reset --hard"
check 2 "clean -fd in sibling worktree"         "git -C $BASE/wt clean -fd"
check 2 "bare stash in sibling worktree"        "git -C $BASE/wt stash"
check 2 "destructive command later in a chain"  "cd /tmp && git -C $BASE/wt reset --hard"

# --- Judged by meaning, not word order (#322, #125) -------------------------
#
# The hook parses each git invocation: global options are skipped, the first
# remaining word is the subcommand, and only that subcommand's own arguments
# are judged. A branch that exists in the repo but is not checked out anywhere
# gives the "switch to an existing branch" cases something to switch to.
git -C "$BASE/main" branch -q spare
git -C "$BASE/main" update-ref refs/remotes/origin/develop HEAD

# Allowed: creating or switching branches never discards work (D2, D3).
check 0 "checkout --no-track -b (option before -b)" "git -C $BASE/wt checkout --no-track -b issue-1-x origin/develop"
check 0 "checkout -b --no-track (option after -b)"  "git -C $BASE/wt checkout -b issue-1-x --no-track origin/develop"
check 0 "switch --no-track -c"                      "git -C $BASE/wt switch --no-track -c issue-1-x origin/develop"
check 0 "checkout --detach"                         "git -C $BASE/wt checkout --detach origin/develop"
check 0 "checkout --orphan"                         "git -C $BASE/wt checkout --orphan x"
check 0 "checkout --track remote branch"            "git -C $BASE/wt checkout --track origin/develop"
check 0 "checkout existing branch (D2)"             "git -C $BASE/wt checkout spare"
check 0 "switch existing branch (D2)"               "git -C $BASE/wt switch spare"
check 0 "checkout DWIM remote-only branch (D2)"     "git -C $BASE/wt checkout develop"
check 0 "checkout - (previous branch)"              "git -C $BASE/wt checkout -"
check 0 "checkout -B (D3)"                          "git -C $BASE/wt checkout -B x origin/develop"
check 0 "switch -C (D3)"                            "git -C $BASE/wt switch -C x origin/develop"

# Allowed: a verb word outside the subcommand position (#125).
check 0 "add a path containing 'restore'"           "git -C $BASE/wt add docs/restore-runbook.md"
check 0 "grep for 'reset'"                          "git -C $BASE/wt grep -e reset"
check 0 "log --grep=clean"                          "git -C $BASE/wt log --grep=clean"
check 0 "show a path containing 'stash'"            "git -C $BASE/wt show HEAD:x/stash.sh"
check 0 "diff -- a path containing 'stash'"         "git -C $BASE/wt diff -- src/stash/"
check 0 "-c value containing a verb"                "git -C $BASE/wt -c alias.x=reset status"

# Blocked: checkout forms that restore paths or force (D4).
check 2 "checkout HEAD -- files"                    "git -C $BASE/wt checkout HEAD -- f.txt"
check 2 "checkout --force"                          "git -C $BASE/wt checkout --force"
check 2 "checkout -f with a branch"                 "git -C $BASE/wt checkout -f spare"
check 2 "checkout -qf (short cluster)"              "git -C $BASE/wt checkout -qf spare"
check 2 "checkout --forc (abbreviated --force)"     "git -C $BASE/wt checkout --forc spare"
check 2 "checkout -B with --force"                  "git -C $BASE/wt checkout -B x --force origin/develop"
check 2 "checkout a path, no ref (D4)"              "git -C $BASE/wt checkout f.txt"
check 2 "checkout <ref> <path> (D4)"                "git -C $BASE/wt checkout HEAD f.txt"
check 2 "checkout . (D4)"                           "git -C $BASE/wt checkout ."
check 2 "checkout -p (interactive path restore)"    "git -C $BASE/wt checkout -p"
check 2 "switch -f"                                 "git -C $BASE/wt switch -f spare"
check 2 "switch --force"                            "git -C $BASE/wt switch --force spare"
check 2 "switch --discard-changes"                  "git -C $BASE/wt switch --discard-changes spare"
check 2 "stash push"                                "git -C $BASE/wt stash push"
check 2 "stash -u (implicit push)"                  "git -C $BASE/wt stash -u"
check 2 "stash clear"                               "git -C $BASE/wt stash clear"

# Blocked: judged per invocation, so a chain or global options do not hide it.
check 2 "destructive second invocation in a chain"  "git -C $BASE/wt add x && git -C $BASE/wt reset --hard"
check 2 "harmless first target, foreign second"     "git -C $BASE/main reset --hard; git -C $BASE/wt reset --hard"
check 2 "global options before the subcommand"      "git -C $BASE/wt -c core.x=y --no-pager reset --hard"
check 2 "quoted -C target"                          "git -C \"$BASE/wt\" reset --hard"
check 2 "inside a command substitution"             "echo \$(git -C $BASE/wt reset --hard)"
check 2 "backslash-newline continuation"            "git -C $BASE/wt \\
  reset --hard"
check 0 "foreign harmless, own destructive"         "git -C $BASE/wt status && git -C $BASE/main reset --hard"
check 0 "make -C is not git"                        "make -C $BASE/wt clean"
check 2 "inside backticks"                          "echo \`git -C $BASE/wt reset --hard\`"
check 2 "subshell closed with );"                   "(git -C $BASE/wt reset --hard);ls"

# PR #365 review: globs, inline aliases, abbreviations, redirects, variables.
check 2 "checkout '*' is a pathspec glob, not a remote branch (D7)" "git -C $BASE/wt checkout '*'"
check 2 "checkout 'dev*' is a pathspec glob (D7)"   "git -C $BASE/wt checkout 'dev*'"
check 2 "inline alias for reset --hard"             "git -C $BASE/wt -c alias.x='reset --hard' x"
check 2 "inline alias, name in other case"          "git -C $BASE/wt -c Alias.X='reset --hard' x"
check 2 "inline shell alias"                        "git -C $BASE/wt -c alias.x='!git reset --hard' x"
check 0 "inline alias for a branch switch"          "git -C $BASE/wt -c alias.co=checkout co spare"
check 2 "checkout --pathspec-fr (abbreviated)"      "git -C $BASE/wt checkout --pathspec-fr=list.txt"
check 2 "checkout --pathspec-from-file"             "git -C $BASE/wt checkout --pathspec-from-file list.txt"
check 0 "checkout branch with 2>&1"                 "git -C $BASE/wt checkout spare 2>&1"
check 0 "checkout branch with >/dev/null"           "git -C $BASE/wt checkout spare >/dev/null"
check 2 "reset --hard with a redirect"              "git -C $BASE/wt reset --hard 2>/dev/null"
export FOREIGN_WT_TEST_DIR=$BASE/wt
check 2 "-C target via \$VAR"                       "git -C \"\$FOREIGN_WT_TEST_DIR\" reset --hard"
check 2 "-C target via \${VAR}"                     "git -C \${FOREIGN_WT_TEST_DIR} reset --hard"

# PR #365 second review: fail closed when the split cannot be trusted.
check 2 "# comment line before the git call"        "# restore sibling
git -C $BASE/wt checkout -- ."
check 2 "# inside a word swallows the rest"         "echo \${#a[@]}; git -C $BASE/wt reset --hard"
check 2 "\$(...) inside double quotes"              "echo \"\$(git -C $BASE/wt reset --hard)\""
check 2 "backticks inside double quotes"            "echo \"\`git -C $BASE/wt reset --hard\`\""
check 2 "unbalanced quote in a heredoc body"        "git -C $BASE/wt reset --hard && cat <<EOF
don't
EOF"
check 0 "uncertain split, no destructive verb"      "# note
git -C $BASE/wt status"
check 0 "uncertain split, own tree only"            "# note
git -C $BASE/main reset --hard"

# PR #365 second review: abbreviations, trailing --, redirects, more verbs.
check 2 "checkout --f (shortest --force)"           "git -C $BASE/wt checkout --f spare"
check 2 "switch --f (shortest --force)"             "git -C $BASE/wt switch --f spare"
check 0 "checkout <branch> -- (disambiguation, D2)" "git -C $BASE/wt checkout spare --"
check 0 "subshell with a clustered )>"              "(git -C $BASE/wt checkout spare)>/dev/null"
check 2 "subshell )> with a destructive call"       "(git -C $BASE/wt reset --hard)>/dev/null"
check 2 "process substitution <(...)"               "cat <(git -C $BASE/wt reset --hard)"
check 2 "read-tree -u --reset"                      "git -C $BASE/wt read-tree -u --reset HEAD"
check 0 "read-tree --reset without -u"              "git -C $BASE/wt read-tree --reset HEAD"
check 2 "checkout-index -f -a"                      "git -C $BASE/wt checkout-index -f -a"
check 2 "checkout-index -af (cluster)"              "git -C $BASE/wt checkout-index -af"
check 0 "checkout-index without force"              "git -C $BASE/wt checkout-index -a"
check 2 "worktree remove --force"                   "git -C $BASE/wt worktree remove --force $BASE/wt"
check 0 "worktree remove without force"             "git -C $BASE/wt worktree remove $BASE/wt"
check 0 "worktree list"                             "git -C $BASE/wt worktree list"

# PR #365 third review: never less strict than the whole-line check (1B).
check 2 "inline alias shadowing a builtin is ignored" "git -C $BASE/wt -c alias.reset=status reset --hard"
check 2 "--attr-source takes the next word"         "git -C $BASE/wt --attr-source HEAD reset --hard"
check 2 "unknown global option"                     "git -C $BASE/wt --some-new-option reset --hard"
check 2 "recursive inline alias"                    "git -C $BASE/wt -c alias.a=b -c alias.b='reset --hard' a"
check 2 "--config-env alias"                        "X='reset --hard' git -C $BASE/wt --config-env alias.y=X y"
check 2 "bash -c with git not first"                "bash -c 'cd /tmp && git -C $BASE/wt reset --hard'"
check 2 "eval with git not first"                   "eval \"true; git -C $BASE/wt reset --hard\""
check 2 "rebase -x runs a command"                  "git -C $BASE/wt rebase -x 'git reset --hard' HEAD"
check 2 "-c value runs a command"                   "git -C $BASE/wt -c core.pager='git reset --hard' log"
check 2 "grep -O runs a pager command"              "git -C $BASE/wt grep -O'git reset --hard' x"
check 0 "--attr-source with a branch switch"        "git -C $BASE/wt --attr-source HEAD checkout --no-track -b y origin/develop"
check 0 "commit message naming a verb"              "git -C $BASE/wt commit -m 'reset the parser'"
check 2 "worktree remove --force of a sibling via own -C" "git -C $BASE/main worktree remove --force $BASE/wt"
check 2 "worktree remove --force by relative path"  "git -C $BASE/main worktree remove --force ../wt"
check 2 "worktree remove --force by worktree name"  "git -C $BASE/main worktree remove -f wt"
check 0 "worktree remove --force of the own tree"   "git -C $BASE/wt worktree remove --force $BASE/main"

# PR #365 fourth review (decision 1A, findings 1-5).
check 2 "env -C is no parser target; whole-line check blocks (1A)" "env -C $BASE/wt git reset --hard"
check 2 "process substitution as a redirect target" "git -C $BASE/wt status > >(git -C $BASE/wt reset --hard)"
check 2 "process substitution after 2>"             "git -C $BASE/wt status 2> >(git -C $BASE/wt reset --hard)"
check 0 "redirect target after a word still skipped" "git -C $BASE/wt status > /dev/null"
check 2 "checkout --no-guess of a remote branch is a path" "git -C $BASE/wt checkout --no-guess develop"
check 2 "checkout --no-g (abbreviated --no-guess)"  "git -C $BASE/wt checkout --no-g develop"
check 2 "-c checkout.guess=false: remote branch is a path" "git -C $BASE/wt -c checkout.guess=false checkout develop"
check 0 "--no-guess then --guess: DWIM again"       "git -C $BASE/wt checkout --no-guess --guess develop"
check 0 "--no-guess with a local branch"            "git -C $BASE/wt checkout --no-guess spare"
check 2 "alias body starting with -p"               "git -C $BASE/wt -c alias.x='-p checkout HEAD f.txt' x"
check 2 "alias body starting with --no-pager"       "git -C $BASE/wt -c alias.x='--no-pager reset --hard' x"
check 2 "alias body starting with another option"   "git -C $BASE/wt -c alias.x='--bogus checkout spare' x"
check 0 "alias body -p with a branch switch"        "git -C $BASE/wt -c alias.x='-p checkout spare' x"
check 0 "quoted # in a commit message (#125)"       "git -C $BASE/wt commit -m 'reset parser (#125)'"
check 0 "quoted # in double quotes (#125)"          "git -C $BASE/wt commit -m \"reset parser (#125)\""
check 2 "quoted # does not hide a destructive call" "git -C $BASE/wt commit -m 'x (#1)'; git -C $BASE/wt reset --hard"
check 2 "unquoted # after a quoted one"             "git -C $BASE/wt commit -m '#1' # reset
git -C $BASE/wt reset --hard"

# Allowed: read-only stash verbs.
check 0 "stash list is read-only"               "git -C $BASE/wt stash list"
check 0 "stash show is read-only"               "git -C $BASE/wt stash show"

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

# Inspecting the shared stack stays free from anywhere — that is how you find out
# whose entry it is before touching it.
check 0 "stash list from the other tree"         "git -C $BASE/main stash list"
check 0 "stash show from the other tree"         "git -C $BASE/main stash show stash@{0}"

# PR #365 fourth review, finding 6: a pop without -C acts on the caller's own
# tree; a foreign -C elsewhere on the line has no say over it. The stash-origin
# check of before #322 (against the first -C on the line) still applies: here
# the top entry was raised on `other`, the branch of wt.
check 0 "own stash pop next to a foreign -C"     "git -C $BASE/wt log -1 && git stash pop"
check 2 "own stash pop does not hide a reset"    "git -C $BASE/wt log -1 && git stash pop && git -C $BASE/wt reset --hard"
check 2 "origin check against the first -C (as main)" "git -C $BASE/main log -1 && git stash pop"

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

# The short form `stash pop N` names stash@{N}. Fixture: raise an entry on the
# main tree's own branch on top of the one raised in wt, so stash@{0} is the
# caller's and stash@{1} belongs to the other branch.
(
  cd "$BASE/main" || exit 1
  echo changed >> f.txt
  git stash push -q -m "raised-in-main"
) >/dev/null 2>&1

check 0 "pop the own top entry"                 "git -C $BASE/main stash pop"
check 2 "pop 1: short form of another branch's entry" "git -C $BASE/main stash pop 1"
check 2 "apply --index 1: short form after a flag"    "git -C $BASE/main stash apply --index 1"
check 2 "pop 1 >/dev/null: 1 is the entry, not an fd" "git -C $BASE/main stash pop 1 >/dev/null"
check 0 "pop 1>/dev/null: 1 is an fd"                 "git -C $BASE/main stash pop 1>/dev/null"

if [ $fail -eq 0 ]; then
  echo "all tests passed"
else
  echo "some tests failed"
fi
exit $fail
