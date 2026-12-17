#!/bin/bash
# Tests that the queue-run review rules of #503/#507 stay consistent across
# their four documents.
#
# Usage:
#   bin/tests/test-skill-queue-run-rules.sh
#
# The limits THREAD_BUDGET and HIGH_THRESHOLD are defined once, in the
# "Limits" table of skills/queue-run/SKILL.md (#507 D2); the references and
# docs/escalation-list.md name them and repeat no value, so a change of a
# limit is one edit. Every re-review is a delta review with the MEDIUM/LOW
# body opt-in (#507 D3), and the second thread round of #444 D1 is gone.
#
# Only tracked files are checked.

set -uo pipefail

REPO_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)

PASS=0; FAIL=0

check() { # name expected actual
    if [[ "$2" == "$3" ]]; then echo "  PASS: $1"; PASS=$((PASS+1))
    else echo "  FAIL: $1 (expected '$2', got '$3')"; FAIL=$((FAIL+1)); fi
}

SKILL="skills/queue-run/SKILL.md"
REFS=(skills/queue-run/references/review-and-fix.md
      skills/queue-run/references/rework.md
      docs/escalation-list.md)
LIMITS=(THREAD_BUDGET HIGH_THRESHOLD)
RE_ARGS='--since <reviewed-sha> --medium-low-in-body --post'
# A limit followed by `=` or a table cell and a number: a definition.
DEF_RE='(THREAD_BUDGET|HIGH_THRESHOLD)`?[[:space:]]*(=|\|)[[:space:]]*[0-9]'

echo "--- limits defined once, in the Limits table of SKILL.md ---"
check "SKILL.md has a Limits section" "1" \
    "$(grep -c '^## Limits$' "$REPO_DIR/$SKILL")"
check "SKILL.md defines THREAD_BUDGET as 10" "1" \
    "$(grep -cF '| `THREAD_BUDGET` | 10 |' "$REPO_DIR/$SKILL")"
check "SKILL.md defines HIGH_THRESHOLD as 5" "1" \
    "$(grep -cF '| `HIGH_THRESHOLD` | 5 |' "$REPO_DIR/$SKILL")"
others=$(git -C "$REPO_DIR" ls-files -z -- skills docs \
    | xargs -0 grep -lE "$DEF_RE" -- 2>/dev/null | grep -vxF "$SKILL")
check "no other file under skills/ or docs/ defines a limit" "" "$others"

echo "--- the references name both limits ---"
for doc in "${REFS[@]}"; do
    for name in "${LIMITS[@]}"; do
        check "$doc names $name" "yes" \
            "$(grep -qF "$name" "$REPO_DIR/$doc" && echo yes || echo no)"
    done
done

echo "--- re-reviews are delta reviews with the body opt-in ---"
for doc in "$SKILL" skills/queue-run/references/review-and-fix.md \
           skills/queue-run/references/rework.md; do
    check "$doc gives the re-review '$RE_ARGS'" "yes" \
        "$(tr '\n' ' ' < "$REPO_DIR/$doc" | tr -s ' ' | grep -qF -- "$RE_ARGS" && echo yes || echo no)"
done

echo "--- the second thread round is gone ---"
check "no -fix-2 / -review-3 measurement under skills/queue-run" "" \
    "$(grep -rlE -- '-fix-2|-review-3' "$REPO_DIR/skills/queue-run")"
check "no 'Second thread round' rule heading" "" \
    "$(grep -rl '\*\*Second thread round\*\*' "$REPO_DIR/skills/queue-run")"

echo
echo "Results: $PASS passed, $FAIL failed"
[[ "$FAIL" -eq 0 ]]
