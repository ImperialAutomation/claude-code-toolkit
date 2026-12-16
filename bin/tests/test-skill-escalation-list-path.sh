#!/bin/bash
# Tests that the skills name the escalation list by a path that resolves from
# any project repo.
#
# Usage:
#   bin/tests/test-skill-escalation-list-path.sh
#
# The skills run in a project repo, not in the toolkit. A bare
# `docs/escalation-list.md` resolves against the project root, where the file
# does not exist, and an auto run that cannot read the list skipped the
# escalation categories and adopted a decision that should have escalated
# (#301). So every mention under skills/ must be
# `<toolkit-root>/docs/escalation-list.md`, and a file that mentions it must
# say how `<toolkit-root>` resolves: through `~/.claude/bin/toolkit-root.sh`.
# A direct `readlink -f ~/.claude/skills` has no allow rule in the shipped
# settings and prompts on a fresh install (#441), so no file under skills/ may
# tell the agent to run it.
#
# Only tracked files are checked: an untracked skills/.trash/ is not shipped.

set -uo pipefail

REPO_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)

T=$(mktemp -d)
trap 'rm -rf "$T"' EXIT
PASS=0; FAIL=0

check() { # name expected actual
    if [[ "$2" == "$3" ]]; then echo "  PASS: $1"; PASS=$((PASS+1))
    else echo "  FAIL: $1 (expected '$2', got '$3')"; FAIL=$((FAIL+1)); fi
}

LIST='docs/escalation-list\.md'
PREFIX='<toolkit-root>/'
RESOLVE='~/.claude/bin/toolkit-root.sh'
# `readlink|realpath [-opts|--long-opts] ~/.claude/skills`, also with $HOME /
# ${HOME}, quoted whole or only around the variable ("$HOME"/...), matched on
# the file with newlines folded to spaces so a reflowed line that splits the
# command is still caught.
PROMPTING='(readlink|realpath)[[:space:]]+(-[-[:alnum:]=]+[[:space:]]+)*["'\'']?(~|\$HOME|\$\{HOME\})["'\'']?/\.claude/skills'

# bad_mentions <repo>: one line per offending file under skills/, sorted:
#   <path>: bare      a mention without the <toolkit-root>/ prefix
#   <path>: no-root   a mention, but the file never says how the root resolves
#   <path>: readlink  the file names the prompting `readlink -f ~/.claude/skills`
bad_mentions() {
    local repo="$1" path
    git -C "$repo" ls-files -- skills | while read -r path; do
        tr '\n' ' ' < "$repo/$path" | grep -qE "$PROMPTING" && echo "$path: readlink"
        grep -qE "$LIST" "$repo/$path" || continue
        if grep -oE "(${PREFIX})?${LIST}" "$repo/$path" | grep -qv "^${PREFIX}"; then
            echo "$path: bare"
        fi
        grep -qF "$RESOLVE" "$repo/$path" || echo "$path: no-root"
    done | sort
}

echo "== fixture: the check finds what it should =="
F="$T/repo"
mkdir -p "$F/skills/a" "$F/skills/b" "$F/skills/c" "$F/skills/d" "$F/skills/e" "$F/skills/f" \
    "$F/skills/g" "$F/skills/h" "$F/skills/i" "$F/skills/j" "$F/skills/k"
git -C "$F" init -q
printf 'Read `docs/escalation-list.md`.\n' > "$F/skills/a/SKILL.md"
printf 'Root: `~/.claude/bin/toolkit-root.sh`.\nRead `<toolkit-root>/docs/escalation-list.md` and `docs/escalation-list.md`.\n' > "$F/skills/b/SKILL.md"
printf 'Read `<toolkit-root>/docs/escalation-list.md`.\n' > "$F/skills/c/SKILL.md"
printf 'Root: `~/.claude/bin/toolkit-root.sh`.\nRead `<toolkit-root>/docs/escalation-list.md`.\n' > "$F/skills/d/SKILL.md"
printf 'Root: parent of `readlink -f ~/.claude/skills`.\nRead `<toolkit-root>/docs/escalation-list.md`.\n' > "$F/skills/e/SKILL.md"
printf 'Toolkit repo: parent of `readlink -f ~/.claude/skills`.\n' > "$F/skills/f/SKILL.md"
printf 'Toolkit repo: parent of `readlink -f\n~/.claude/skills`, wrapped.\n' > "$F/skills/g/SKILL.md"
printf 'Toolkit repo: `readlink "$HOME/.claude/skills"`; not `readlink` alone.\n' > "$F/skills/h/SKILL.md"
printf 'Toolkit repo: `readlink --canonicalize ~/.claude/skills`.\n' > "$F/skills/i/SKILL.md"
printf 'Toolkit repo: `readlink -f "$HOME"/.claude/skills`.\n' > "$F/skills/j/SKILL.md"
printf 'Toolkit repo: `realpath ~/.claude/skills`.\n' > "$F/skills/k/SKILL.md"
git -C "$F" add -A
check "fixture reports bare mentions, a missing root definition and readlink" \
    $'skills/a/SKILL.md: bare\nskills/a/SKILL.md: no-root\nskills/b/SKILL.md: bare\nskills/c/SKILL.md: no-root\nskills/e/SKILL.md: no-root\nskills/e/SKILL.md: readlink\nskills/f/SKILL.md: readlink\nskills/g/SKILL.md: readlink\nskills/h/SKILL.md: readlink\nskills/i/SKILL.md: readlink\nskills/j/SKILL.md: readlink\nskills/k/SKILL.md: readlink' \
    "$(bad_mentions "$F")"

echo "== this repository =="
check "every mention under skills/ is <toolkit-root>/docs/escalation-list.md, the root from toolkit-root.sh, no readlink" \
    "" "$(bad_mentions "$REPO_DIR")"

echo "== unreadable list stops an auto run =="
REFINE="$REPO_DIR/skills/refine/SKILL.md"
QUEUE="$REPO_DIR/skills/queue-run/SKILL.md"
check "refine names the Stopped: outcome" "yes" \
    "$(grep -qF 'Stopped: escalation list unreadable at' "$REFINE" && echo yes || echo no)"
check "queue-run Step A reports FAILED on a refine Stopped:" "yes" \
    "$(tr '\n' ' ' < "$QUEUE" | grep -qE 'ended with `Stopped:`[^.]*\), stop here and report FAILED' && echo yes || echo no)"

echo
echo "Results: $PASS passed, $FAIL failed"
[[ "$FAIL" -eq 0 ]]
