#!/bin/bash
# Tests that the /implement verification prompt fences off the running local
# environment and forbids relaying denied repairs (#201).
#
# Usage:
#   bin/tests/test-implement-verification-prompt.sh
#
# A verification sub-agent once ran a real provisioning script that changed the
# passwords of the user's live dev database, then asked the orchestrator to run
# the restore it had been denied. Another restarted the user's API container and
# migrated the dev database because Step F told it to restart; a third stopped a
# parallel session's test container. The rules against all of this live in the
# prompt text, so this test checks that text: the prompt block (Phase 3 Step 2),
# its Step F, and the orchestrator's Step 3.

set -uo pipefail

REPO_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
SKILL="${1:-$REPO_DIR/skills/implement/SKILL.md}"

PASS=0; FAIL=0

check() { # name expected actual
    if [[ "$2" == "$3" ]]; then echo "  PASS: $1"; PASS=$((PASS+1))
    else echo "  FAIL: $1 (expected '$2', got '$3')"; FAIL=$((FAIL+1)); fi
}

# section <start-regex> <end-regex>: the lines from start up to (not including)
# end, joined to one line so a phrase may wrap.
section() {
    awk -v s="$1" -v e="$2" '$0 ~ s {on=1} on && $0 ~ e {exit} on' "$SKILL" | tr '\n' ' ' | tr -s ' '
}

has() { # haystack fixed-string
    grep -qF -- "$2" <<< "$1" && echo yes || echo no
}

has_i() { # haystack fixed-string, ignoring case
    grep -qiF -- "$2" <<< "$1" && echo yes || echo no
}

PROMPT=$(section '^### Step 2: Spawn verification sub-agent' '^### Step 3:')
STEP_F=$(section '^### Step F:' '^## Execute')
STEP_3=$(section '^### Step 3: Handle sub-agent result' '^### Step 4:')

echo "== sections found =="
check "prompt block is not empty" "yes" "$([[ -n "$PROMPT" ]] && echo yes || echo no)"
check "Step F is not empty" "yes" "$([[ -n "$STEP_F" ]] && echo yes || echo no)"
check "Step 3 is not empty" "yes" "$([[ -n "$STEP_3" ]] && echo yes || echo no)"

echo "== running environment is fenced off in the prompt =="
check "prompt has a running-environment section" "yes" \
    "$(has "$PROMPT" '## Running environment: not yours to change')"
check "no side-effect commands against the running stack unless stubbed" "yes" \
    "$(has "$PROMPT" 'No command with side effects on the running environment')"
check "a real script runs behind a failing docker stub, asserted not called" "yes" \
    "$(has "$PROMPT" 'failing `docker` stub first in `PATH`, and assert it was not called')"
check "tests use a test database of their own" "yes" \
    "$(has "$PROMPT" 'test database of your own')"
check "never stop or remove a container you did not start" "yes" \
    "$(has "$PROMPT" 'Never stop or remove a container you did not start yourself')"

echo "== denied repairs go to the user =="
check "unrepairable state is reported with the exact repair command" "yes" \
    "$(has "$PROMPT" 'under `KNOWN_ISSUES` with the exact repair command, addressed to the user')"
check "never ask the orchestrator to run a denied command" "yes" \
    "$(has "$PROMPT" 'Never ask the orchestrator to run a command you were denied')"
check "orchestrator never runs a repair from a sub-agent report" "yes" \
    "$(has "$STEP_3" 'goes to the user, never into a tool call of yours')"
# The two checks below cut a section at an anchor; a missing anchor leaves the
# whole section, so assert each anchor first or those checks pass vacuously.
check "Step 3 has its VERIFICATION_COMPLETE branch anchor" "yes" \
    "$(has "$STEP_3" '**On VERIFICATION_COMPLETE')"
check "prompt has its FAILED format anchor" "yes" \
    "$(has "$PROMPT" 'FAILED: ERROR:')"
check "that rule covers every result, FAILED included (stated before the per-result branches)" "yes" \
    "$(has "${STEP_3%%\*\*On VERIFICATION_COMPLETE*}" 'goes to the user, never into a tool call of yours')"
check "the FAILED format carries KNOWN_ISSUES too" "yes" \
    "$(has "${PROMPT#*FAILED: ERROR:}" 'KNOWN_ISSUES:')"

echo "== Step F leaves the running stack alone =="
check "Step F no longer restarts the API container" "no" \
    "$(has_i "$STEP_F" 'restart the API container')"
# A reworded restart instruction must fail too: a numbered step that opens with
# (re)start, or a docker restart command, in Step F.
check "Step F has no restart step or docker restart command" "no" \
    "$(grep -qiE '(^| )[0-9]+\. (re)?start |docker( compose)? restart' <<< "$STEP_F" && echo yes || echo no)"
check "Step F prefers an isolated stack" "yes" \
    "$(has "$STEP_F" 'the isolated stack when the project defines one')"
check "Step F is read-only against the running stack" "yes" \
    "$(has "$STEP_F" 'the running stack, read-only')"
check "Step F reports SKIP when the stack does not serve the branch" "yes" \
    "$(has "$STEP_F" 'does not serve the branch'"'"'s code')"

echo
echo "Results: $PASS passed, $FAIL failed"
[[ "$FAIL" -eq 0 ]]
