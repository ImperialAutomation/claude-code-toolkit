#!/usr/bin/env bash
# queue-claim.sh: claim and release issues of the agent queue (queue runner).
#
# Usage:
#   queue-claim.sh [--repo <dir>] claim [--rework]
#   queue-claim.sh [--repo <dir>] [<release-options>] release <N> pr <url> [<message-file>]
#   queue-claim.sh [--repo <dir>] [<release-options>] release <N> rework <url> [<message-file>]
#   queue-claim.sh [--repo <dir>] [<release-options>] release <N> escalated
#   queue-claim.sh [--repo <dir>] [<release-options>] release <N> failed <message-file>
#   queue-claim.sh [--repo <dir>] pr-state <pr> working|needs-decision|ready
#   queue-claim.sh [--tokens <json-file>] log-runner
#
# Works on the GitHub repository of <dir> (default: the current directory).
# The labels are described in docs/escalation-list.md.
#
# PR state (#470): a loop PR carries exactly one of three labels, set at every
# transition, so the PR list shows whether the human can merge it:
#   working         draft + `queue:working`: a sub-agent of the loop works on
#                   it; GitHub does not merge a draft
#   needs-decision  ready for review + `queue:needs-decision`: answer first
#   ready           ready for review + `queue:ready`: may be merged
# Setting one removes the other two. A missing state label is created in the
# repository (never with --force). A failed conversion to a draft (a plan
# without drafts) is a warning: the label still shows the state. A failed
# label edit, or a failed conversion out of a draft, is exit 1.
#
# Release options, each optional; all but --tokens only fill run log columns:
# --tokens <json-file>         the `agent-tokens.py --json` output for the
#                              issue's whole sub-agent tree. Every release
#                              comment carries one `tokens: <summary>` line,
#                              or `tokens: unknown` without this option. A
#                              missing or malformed file is a usage error.
# --review <verdict>           verdict of the first review: APPROVE, BLOCKING,
#                              HUMAN, or error (no review could be posted).
# --review-final <verdict>     verdict after the fix round, same values.
# --review-findings <count>    number of findings in the first review.
# --review-tokens <json-file>  `agent-tokens.py --json` of the review phase.
# --fix-tokens <json-file>     `agent-tokens.py --json` of the fix round.
# A --review-tokens or --fix-tokens file that is missing or malformed is a
# warning: that phase's token columns stay empty and the release goes on.
#
# Every release appends one row to the run log ~/.claude/queue-runs.tsv
# (QUEUE_RUNS_LOG overrides the path): date, issue, outcome, PR URL (empty
# when none), the four token totals and the agent count, `unknown` in those
# five columns without --tokens, the session id ($CLAUDE_CODE_SESSION_ID,
# empty when unset) that queue-budget.sh counts as the 10th column, then
# `review`, `review_final`, `review_findings`, and the four token totals plus
# agent count of the review phase (`review_` prefix) and of the fix round
# (`fix_` prefix). Each of those is empty when its option is not given. A new
# file gets a header line first; an older header (without `session`, #251, or
# without the review columns, #297) is extended in place, keeping the file
# mode; its old rows keep their field count. The row is written once the
# labels are updated; a log that cannot be written is a warning, not a failed
# release.
#
# claim     Takes the open `agent-ready` issue with the highest priority
#           label (`priority:critical`, `high`, `medium`, `low`), the oldest
#           by creation date within one priority, that has none of
#           `agent-wip`, `needs-human`, `epic`, `agent-pr` or `agent-rework`,
#           adds `agent-wip` and prints its number. Prints nothing when the
#           queue is empty.
#           An issue without a priority label is never claimed: it gets
#           `needs-triage` (when missing) and a line on stderr. Only the
#           priority label decides; `needs-triage` itself is ignored and never
#           removed (#309).
#           Labels are not atomic, so each candidate is re-read right before
#           and right after the claim: claimed by someone else in between,
#           skip it; no longer claimable after our claim (closed, escalated,
#           made an epic), drop our `agent-wip` again. Either way the next
#           candidate is tried. An `agent-failed` issue is claimable: that is
#           its one retry.
# claim --rework
#           The same order, for the open `agent-rework` issues that have none
#           of `agent-wip`, `needs-human`, `epic` (#300, D4). Only a human sets
#           `agent-rework`, on an issue whose agent PR needs another round, so
#           one without a priority label is still claimed, after the others.
#           First it takes the PRs the human handed back on the PR itself
#           (#377, `queue-decision-card.py handback`): `agent-rework` on the
#           PR, or a human reply to the PR's decision card while
#           `needs-human` is on the PR or its issue. For each such PR it
#           drops `needs-human` from its open `agent-pr` closing issues and
#           adds `agent-rework` there, then drops `needs-human` and
#           `agent-rework` from the PR, and names the PR (and the reply) on
#           stderr, with a warning when the reply is not in the card's answer
#           format. The human never edits issue labels for a rework. A label
#           edit that fails skips that PR with a warning (its issues are not
#           claimed in this call; the next one retries the move) and does not
#           stop the claim.
#           Rework cap (#503 D4, #508): one rework round per PR, the
#           REWORK_ROUND_LIMIT of queue-decision-card.py, which also decides
#           what counts as a round (its round comment; an escalated or failed
#           rework posts none and keeps its retry). A hand-back of a PR that
#           reached it (`rework_limit_reached` of its handback row) is
#           refused before any label moves, and so is an issue-side
#           `agent-rework` whose only open closing PR reached it
#           (`queue-decision-card.py rework-limit`); the claim goes on with
#           the next candidate. The refusal, in this order (#515): the PR in
#           `needs-decision`; one `<!-- queue-runner -->` comment on the PR,
#           "rework limit reached (`REWORK_ROUND_LIMIT` round):
#           merge, close or take over by hand" (it also moves the reply
#           cutoff past the human's reply); `agent-rework` off the PR, then off its open
#           issues, which get `needs-human` instead, so
#           `queue-decision-card.py waiting` lists the PR; one line on
#           stderr. `needs-human` already on the PR or an issue stays. The
#           human then merges, closes or takes the PR over by hand; a second
#           claim --rework leaves it alone. A failed gh step warns and skips
#           the PR (its issues are not claimed in this call); the steps after
#           it do not run, so the trigger stays and the next claim retries
#           the refusal, which may post a second comment.
#           The open PR closing the claimed issue is put in the state
#           `working` when it is the only one, whatever its labels: that is
#           the PR the rework round works on. With none or several, the round
#           starts no sub-agent and no PR is touched. When that fails, the
#           issue's `agent-wip` is dropped again and the claim exits 1: a
#           rework never runs on a PR that looks mergeable.
# pr-state <pr> <state>
#           Puts the PR (a number or a .../pull/<n> URL) in <state>. The issue
#           sub-agent runs it with `working` right after it opens the PR.
# release   Ends a claim; every outcome drops `agent-wip`. The PR state is
#           set first, so a failure there leaves the claim in place:
#   pr <url>               comments with the PR link and swaps `agent-ready`
#                          for `agent-pr`, so no later claim opens a second
#                          PR. A PR closed unmerged needs a human to swap
#                          them back. The `agent-pr` label must exist in the
#                          repository. The PR state becomes `ready`, or
#                          `needs-decision` with a message file (also for
#                          `rework`). A PR that closes several issues stays
#                          `working` while another open one of them still has
#                          `agent-wip`, or `agent-rework` without `needs-human`
#                          or `epic` (a rework claim takes it), and becomes
#                          `needs-decision` when another has `needs-human`:
#                          the last release sets its final state.
#   pr <url> <message-file>
#                          the same, and also adds `needs-human` and puts the
#                          file's text (why a human must look, e.g. a review
#                          that could not be posted) in the comment. The PR is
#                          kept; only the human decides what happens next.
#   rework <url> [<message-file>]
#                          after a rework round on the existing PR <url>:
#                          comments like `pr` and swaps `agent-rework` for
#                          `agent-pr`. With a message file it also adds
#                          `needs-human` (a re-review that stayed BLOCKING or
#                          says HUMAN, or a finding left for the human). A
#                          failed or escalated rework uses `failed` or
#                          `escalated`, which keep `agent-rework` (#300, D5).
#   escalated             /refine or the escalation hook already posted the
#                          question; adds `needs-human` only when it is missing
#                          (with a warning), so the issue is never re-claimed.
#                          Comments only the token line; /refine never reads a
#                          `<!-- queue-runner -->` comment as the answer.
#   failed <message-file>  comments with the file's text (the error and what
#                          was attempted). First failure: adds `agent-failed`,
#                          the issue returns to the queue for one retry. When
#                          it already has `agent-failed`: adds `needs-human`
#                          as well, so no later claim takes it (#188, D5).
#   escalated and failed put every open PR closing <N> that is still
#   `working` in the state `needs-decision` (a PR that closes several issues
#   stays `working` as above); other PRs are left alone.
# log-runner  Appends the runner session's own row to the run log (#270),
#           without any gh call: empty issue and PR URL, outcome `runner`,
#           the four token totals and agent count from --tokens (the
#           `agent-tokens.py --session --json` output; `unknown` without it),
#           the session id, empty review and fix columns. Takes no other
#           option (not even --repo); an empty or unset CLAUDE_CODE_SESSION_ID
#           is a usage error. queue-budget.sh stop calls it when a
#           loop stops, and its gate does not count this row as a release.
#           Unlike a release, a log that cannot be written is an error here.
#
# Exit codes:
#   0  done (claim: a number, or nothing for an empty queue)
#   1  gh failed (stderr says which call); the labels may be half-changed.
#      log-runner: the run log could not be written
#   2  usage error or <dir> is not usable

set -uo pipefail

READY_LABEL="agent-ready"
WIP_LABEL="agent-wip"
HUMAN_LABEL="needs-human"
EPIC_LABEL="epic"
FAILED_LABEL="agent-failed"
PR_LABEL="agent-pr"
REWORK_LABEL="agent-rework"
# Labels that make an agent-ready issue unclaimable (#188, D7 for epic; #263
# for agent-pr; #300 for agent-rework, which only claim --rework takes).
SKIP_LABELS=("$WIP_LABEL" "$HUMAN_LABEL" "$EPIC_LABEL" "$PR_LABEL" "$REWORK_LABEL")
# Labels that make an agent-rework issue unclaimable (#300, D4).
REWORK_SKIP_LABELS=("$WIP_LABEL" "$HUMAN_LABEL" "$EPIC_LABEL")
# Claim order, highest first (#309); an issue without one of them sorts last.
PRIORITY_LABELS=("priority:critical" "priority:high" "priority:medium" "priority:low")
# Added to an agent-ready issue that has no priority label; claimability
# never depends on it and claim never removes it (#309, D1).
TRIAGE_LABEL="needs-triage"
# gh issue list returns 30 issues by default; the queue is never this long.
GH_FETCH_LIMIT=200
COMMENT_MARKER="<!-- queue-runner -->"
# Finds the PRs the human handed back for a rework (#377); absolute, since the
# script cds into --repo before it runs.
CARD_SCRIPT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/queue-decision-card.py"
RUNS_LOG="${QUEUE_RUNS_LOG:-$HOME/.claude/queue-runs.tsv}"
UNKNOWN="unknown"
# Keys of the agent-tokens.py --json totals, in log column order. The review_
# and fix_ token columns are derived from it (prefixed_token_columns).
TOKEN_KEYS=(input_tokens cache_creation_input_tokens cache_read_input_tokens output_tokens)
# Last log column: the session that released, so queue-budget.sh can count
# the releases of one /loop (#251, D2). Empty when the variable is unset.
SESSION_COLUMN="session"
SESSION_ID="${CLAUDE_CODE_SESSION_ID:-}"
# Review gate columns after `session` (#288, #297).
AGENTS_KEY="agents"
REVIEW_COLUMNS=(review review_final review_findings)
REVIEW_PREFIX="review_"
FIX_PREFIX="fix_"
REVIEW_VERDICTS=(APPROVE BLOCKING HUMAN error)
# Outcome of the runner session's own row (#270); queue-budget.sh does not
# count it as a release.
RUNNER_OUTCOME="runner"
# PR state (#470): exactly one state label on a loop PR. Each state's label is
# the prefix plus its name.
STATE_WORKING="working"
STATE_DECISION="needs-decision"
STATE_READY="ready"
PR_STATES=("$STATE_WORKING" "$STATE_DECISION" "$STATE_READY")
STATE_LABEL_PREFIX="queue:"
# GitHub's state of an open PR (gh pr view --json state).
PR_OPEN_STATE="OPEN"
declare -A STATE_COLORS=(
    [$STATE_WORKING]="fbca04"
    [$STATE_DECISION]="d93f0b"
    [$STATE_READY]="0e8a16"
)
declare -A STATE_DESCRIPTIONS=(
    [$STATE_WORKING]="Queue runner at work on this PR (draft); do not merge"
    [$STATE_DECISION]="Queue runner waits on a human decision; answer before merging"
    [$STATE_READY]="Queue runner is done; ready to merge"
)

usage() {
    echo "usage: $(basename "$0") [--repo <dir>] claim [--rework] | [<release-options>] release <N> pr|rework <url> [<message-file>] | ... release <N> escalated | ... release <N> failed <message-file> | pr-state <pr> $(IFS='|'; echo "${PR_STATES[*]}") | [--tokens <json-file>] log-runner (see --help)" >&2
    exit 2
}

repo=""
tokens_file=""
review=""
review_final=""
review_findings=""
review_tokens_file=""
fix_tokens_file=""
release_options=false
while [[ $# -gt 0 ]]; do
    case "$1" in
        -h|--help) awk 'NR == 1 { next } /^#/ { sub(/^# ?/, ""); print; next } { exit }' "$0"; exit 0 ;;
        --repo) [[ $# -ge 2 ]] || usage; repo="$2"; shift 2 ;;
        --repo=*) repo="${1#*=}"; shift ;;
        --tokens) [[ $# -ge 2 ]] || usage; tokens_file="$2"; release_options=true; shift 2 ;;
        --tokens=*) tokens_file="${1#*=}"; release_options=true; shift ;;
        --review) [[ $# -ge 2 ]] || usage; review="$2"; release_options=true; shift 2 ;;
        --review=*) review="${1#*=}"; release_options=true; shift ;;
        --review-final) [[ $# -ge 2 ]] || usage; review_final="$2"; release_options=true; shift 2 ;;
        --review-final=*) review_final="${1#*=}"; release_options=true; shift ;;
        --review-findings) [[ $# -ge 2 ]] || usage; review_findings="$2"; release_options=true; shift 2 ;;
        --review-findings=*) review_findings="${1#*=}"; release_options=true; shift ;;
        --review-tokens) [[ $# -ge 2 ]] || usage; review_tokens_file="$2"; release_options=true; shift 2 ;;
        --review-tokens=*) review_tokens_file="${1#*=}"; release_options=true; shift ;;
        --fix-tokens) [[ $# -ge 2 ]] || usage; fix_tokens_file="$2"; release_options=true; shift 2 ;;
        --fix-tokens=*) fix_tokens_file="${1#*=}"; release_options=true; shift ;;
        -*) echo "unknown option: $1" >&2; usage ;;
        *) break ;;
    esac
done

# in_list <value> <item>...: <value> is one of the items.
in_list() {
    local value="$1" item
    shift
    for item in "$@"; do
        [[ "$value" == "$item" ]] && return 0
    done
    return 1
}

# valid_verdict <value>: empty (not given) or one of REVIEW_VERDICTS.
valid_verdict() {
    [[ -z "$1" ]] || in_list "$1" "${REVIEW_VERDICTS[@]}"
}

# read_tokens <json-file>: the four totals, the agent count and the summary of
# an agent-tokens.py --json file, one per line. Returns 1 when the file is
# missing or not that output.
read_tokens() {
    local jq_cols parsed lines
    [[ -f "$1" ]] || return 1
    jq_cols=$(printf '.totals.%s, ' "${TOKEN_KEYS[@]}")
    parsed=$(jq -er "(${jq_cols}.${AGENTS_KEY} | numbers | tostring), .summary | strings" "$1" 2>/dev/null) || return 1
    mapfile -t lines <<< "$parsed"
    [[ ${#lines[@]} -eq $(( ${#TOKEN_KEYS[@]} + 2 )) ]] || return 1
    printf '%s\n' "$parsed"
}

# phase_token_columns <phase> <json-file>: sets phase_columns to the four
# totals and the agent count of one phase; all empty when no file was given or
# the file is unusable (a warning, never a failed release).
phase_token_columns() {
    local parsed i n=$(( ${#TOKEN_KEYS[@]} + 1 ))
    phase_columns=()
    if [[ -n "$2" ]]; then
        if parsed=$(read_tokens "$2"); then
            mapfile -t phase_columns <<< "$parsed"
            phase_columns=("${phase_columns[@]:0:n}")
            return 0
        fi
        echo "warning: $1 tokens unknown, not agent-tokens.py --json output: '$2'; its columns stay empty" >&2
    fi
    for (( i = 0; i < n; i++ )); do phase_columns+=(""); done
}

# parse_tokens_option: sets tokens_line (for the comment) and token_columns
# (the four totals and the agent count) from --tokens, `unknown` without it.
# A missing or malformed file is a usage error.
parse_tokens_option() {
    local key parsed
    local -a parsed_lines
    tokens_line="tokens: $UNKNOWN"
    token_columns=()
    for key in "${TOKEN_KEYS[@]}" "$AGENTS_KEY"; do token_columns+=("$UNKNOWN"); done
    [[ -n "$tokens_file" ]] || return 0
    [[ -f "$tokens_file" ]] || { echo "error: tokens file not found: '$tokens_file'" >&2; exit 2; }
    parsed=$(read_tokens "$tokens_file") \
        || { echo "error: not agent-tokens.py --json output: '$tokens_file'" >&2; exit 2; }
    mapfile -t parsed_lines <<< "$parsed"
    token_columns=("${parsed_lines[@]:0:${#token_columns[@]}}")
    tokens_line="tokens: ${parsed_lines[-1]}"
}

[[ $# -ge 1 ]] || usage
command="$1"; shift

# Validate all arguments before touching anything.
case "$command" in
    claim)
        claim_label="$READY_LABEL"
        claim_skip=("${SKIP_LABELS[@]}")
        # A human set agent-rework, which is triage enough (#309, D3).
        needs_priority=true
        if [[ $# -eq 1 && "$1" == "--rework" ]]; then
            claim_label="$REWORK_LABEL"
            claim_skip=("${REWORK_SKIP_LABELS[@]}")
            needs_priority=false
        elif [[ $# -ne 0 ]]; then
            usage
        fi
        $release_options && { echo "error: --tokens, --review* and --fix-tokens belong to release (--tokens also to log-runner)" >&2; usage; }
        ;;
    release)
        [[ $# -ge 2 ]] || usage
        issue="$1"; outcome="$2"; shift 2
        [[ "$issue" =~ ^[0-9]+$ ]] || { echo "error: issue must be a number: '$issue'" >&2; usage; }
        case "$outcome" in
            pr|rework) [[ ( $# -eq 1 || $# -eq 2 ) && -n "$1" ]] || usage; pr_url="$1"
                       message_file="${2:-}"
                       [[ -z "$message_file" || -f "$message_file" ]] \
                           || { echo "error: message file not found: '$message_file'" >&2; exit 2; } ;;
            escalated) [[ $# -eq 0 ]] || usage ;;
            failed)    [[ $# -eq 1 ]] || usage; message_file="$1"
                       [[ -f "$message_file" ]] || { echo "error: message file not found: '$message_file'" >&2; exit 2; } ;;
            *) echo "unknown outcome: $outcome" >&2; usage ;;
        esac
        parse_tokens_option
        valid_verdict "$review" \
            || { echo "error: --review must be one of ${REVIEW_VERDICTS[*]}: '$review'" >&2; usage; }
        valid_verdict "$review_final" \
            || { echo "error: --review-final must be one of ${REVIEW_VERDICTS[*]}: '$review_final'" >&2; usage; }
        [[ -z "$review_findings" || "$review_findings" =~ ^[0-9]+$ ]] \
            || { echo "error: --review-findings must be a count: '$review_findings'" >&2; usage; }
        # A bad phase measurement only warns: read here, before any gh call.
        phase_token_columns review "$review_tokens_file"
        review_token_columns=("${phase_columns[@]}")
        phase_token_columns fix "$fix_tokens_file"
        fix_token_columns=("${phase_columns[@]}")
        ;;
    log-runner)
        [[ $# -eq 0 ]] || usage
        [[ -z "$repo$review$review_final$review_findings$review_tokens_file$fix_tokens_file" ]] \
            || { echo "error: log-runner takes only --tokens" >&2; usage; }
        # The row is tied to its loop only through the session column.
        [[ -n "$SESSION_ID" ]] \
            || { echo "error: log-runner needs CLAUDE_CODE_SESSION_ID (the row would belong to no loop)" >&2; exit 2; }
        issue=""; outcome="$RUNNER_OUTCOME"; pr_url=""
        parse_tokens_option
        phase_token_columns review ""
        review_token_columns=("${phase_columns[@]}")
        fix_token_columns=("${phase_columns[@]}")
        ;;
    pr-state)
        [[ $# -eq 2 && -n "$1" ]] || usage
        pr_arg="$1"; state_arg="$2"
        in_list "$state_arg" "${PR_STATES[@]}" \
            || { echo "error: state must be one of ${PR_STATES[*]}: '$state_arg'" >&2; usage; }
        $release_options && { echo "error: --tokens, --review* and --fix-tokens belong to release" >&2; usage; }
        ;;
    *) echo "unknown command: $command" >&2; usage ;;
esac

if [[ -n "$repo" ]]; then
    cd "$repo" 2>/dev/null || { echo "error: cannot cd into '$repo'" >&2; exit 2; }
fi

gh_fail() {
    echo "error: gh could not $*" >&2
    exit 1
}

# labels_of <N>: the issue's labels, one per line, prefixed by `state:<STATE>`.
labels_of() {
    gh issue view "$1" --json state,labels \
        --jq '"state:" + .state, .labels[].name'
}

# claimable <labels-of-output>: open, the claim label (agent-ready, or
# agent-rework for claim --rework), and no skip label of that claim.
claimable() {
    grep -qxF "state:OPEN" <<< "$1" || return 1
    grep -qxF -- "$claim_label" <<< "$1" || return 1
    local l
    for l in "${claim_skip[@]}"; do
        grep -qxF -- "$l" <<< "$1" && return 1
    done
    return 0
}

# prioritized <labels-of-output>: has one of PRIORITY_LABELS.
prioritized() {
    local p
    for p in "${PRIORITY_LABELS[@]}"; do
        grep -qxF -- "$p" <<< "$1" && return 0
    done
    return 1
}

# json_array <value>...: the values as a JSON array of strings.
json_array() {
    local a
    a=$(printf '"%s",' "$@")
    echo "[${a%,}]"
}

# triage <N> <has-triage-label>: report an agent-ready issue without a
# priority label and add TRIAGE_LABEL when it is missing (#309, D2).
triage() {
    echo "skipped #$1: no priority label; it needs '$TRIAGE_LABEL'" >&2
    [[ "$2" == true ]] && return 0
    gh issue edit "$1" --add-label "$TRIAGE_LABEL" >/dev/null \
        || gh_fail "add '$TRIAGE_LABEL' to #$1"
}

# repo_name: sets repo_full_name (owner/name, for queue-decision-card.py), once.
repo_full_name=""
repo_name() {
    [[ -n "$repo_full_name" ]] && return 0
    repo_full_name=$(gh repo view --json nameWithOwner --jq .nameWithOwner) \
        || gh_fail "read the repository name"
}

# own_closing_issues <pr>: the numbers of the issues <pr> closes in its own
# repository, one per line. Returns 1 when gh fails or its answer is unreadable.
own_closing_issues() {
    local viewed
    viewed=$(gh pr view "$1" --json url,closingIssuesReferences) || return 1
    jq -r '(.url | sub("/pull/[0-9]+$"; "/issues/")) as $base
           | (.closingIssuesReferences // [])[]
           | select(.url == "\($base)\(.number)") | .number' <<< "$viewed"
}

# refuse_rework <pr>: the PR had its rework rounds (the REWORK_ROUND_LIMIT of
# queue-decision-card.py, #503 D4), so no further round runs on it (#508). In
# this order (#515 D2): read the issues the PR closes; the PR in
# `needs-decision`; one marker comment on the PR saying why and what the human
# does now (the marker also moves the hand-back reply cutoff past the human's
# reply); `agent-rework` off the PR, then off every open issue it closes, which
# gets `needs-human` in the same edit (#515 D3), so `queue-decision-card.py
# waiting` lists the PR again; one line on stderr.
# Each trigger moves only after the steps before it succeeded, so a failed gh
# step warns and returns 1 without the later steps, and the next claim
# --rework finds the PR again and retries: a reply because the comment did not
# move its cutoff, a label because its `agent-rework` is dropped last. A retry
# after a failed label drop posts a second comment.
refuse_rework() {
    local pr="$1" body issues i labels failed=""
    issues=$(own_closing_issues "$pr") || failed="read the issues PR #$pr closes"
    # In a subshell: its gh_fail must not end the claim.
    if [[ -z "$failed" ]] && ! ( set_pr_state "$pr" "$STATE_DECISION" ); then
        failed="put PR #$pr in the state '$STATE_DECISION'"
    fi
    if [[ -z "$failed" ]]; then
        body=$(mktemp)
        printf '%s\nQueue runner: rework limit reached (`REWORK_ROUND_LIMIT` round, `queue-decision-card.py`): merge, close or take over by hand.\n\nThis PR already had its rework round, so this hand-back starts none. `%s` is removed from the PR and its issues; the PR is `%s`.\n' \
            "$COMMENT_MARKER" "$REWORK_LABEL" "$STATE_LABEL_PREFIX$STATE_DECISION" > "$body"
        gh pr comment "$pr" --body-file "$body" >/dev/null || failed="comment on PR #$pr"
        rm -f "$body"
    fi
    if [[ -z "$failed" ]]; then
        gh pr edit "$pr" --remove-label "$REWORK_LABEL" >/dev/null \
            || failed="drop '$REWORK_LABEL' from PR #$pr"
    fi
    for i in $issues; do
        [[ -z "$failed" ]] || break
        labels=$(labels_of "$i") || { failed="read the labels of #$i"; break; }
        grep -qxF "state:OPEN" <<< "$labels" && grep -qxF -- "$REWORK_LABEL" <<< "$labels" || continue
        gh issue edit "$i" --remove-label "$REWORK_LABEL" --add-label "$HUMAN_LABEL" >/dev/null \
            || failed="move '$REWORK_LABEL' to '$HUMAN_LABEL' on #$i"
    done
    if [[ -n "$failed" ]]; then
        echo "warning: skipped refusing the rework of PR #$pr (rework limit reached): gh could not $failed; the next claim --rework retries it" >&2
        return 1
    fi
    echo "refused a rework of PR #$pr: rework limit reached (REWORK_ROUND_LIMIT round); it is '$STATE_LABEL_PREFIX$STATE_DECISION': merge, close or take over by hand" >&2
}

# capped_rework <N>: for claim --rework, succeeds when issue <N> must not be
# claimed because the only open PR closing it had its rework rounds
# (queue-decision-card.py rework-limit); that PR is refused here. A check
# that fails warns and succeeds too (the next claim retries). With no or
# several closing PRs it fails: the round's R1 escalates, as before.
capped_rework() {
    local prs pr limit
    if ! prs=$(closing_prs "$1"); then
        echo "warning: skipped #$1: could not list the PR closing it for the rework limit; the next claim --rework retries it" >&2
        return 0
    fi
    [[ -n "$prs" ]] || return 1
    pr=$(pr_number "$prs")
    repo_name
    if ! limit=$("$CARD_SCRIPT" rework-limit --repo "$repo_full_name" --pr "$pr"); then
        echo "warning: skipped #$1: could not read the rework limit of PR #$pr: $limit; the next claim --rework retries it" >&2
        return 0
    fi
    [[ "$limit" == true ]] || return 1
    refuse_rework "$pr"
    return 0
}

# promote_handbacks: move each PR the human handed back (#377) onto its
# closing issues, so the claim below takes them like an issue-side
# `agent-rework`. Issues first (drop needs-human, add agent-rework), then the
# PR (drop needs-human and agent-rework). Every step is idempotent: a retry
# after a failure in between finds the same PR again (its label, or the
# reply while needs-human is still on the PR) and finishes the move.
# A failed edit skips only that PR: it is reported, its issues land in
# handback_skip so this claim does not take a half-moved rework, and the
# other PRs and the claim go on. A PR that had its rework rounds
# (`rework_limit_reached`) is refused before any label moves (#508).
handback_skip=()
promote_handbacks() {
    local rows parsed pr trigger limit issues url problem i failed
    repo_name
    rows=$("$CARD_SCRIPT" handback --repo "$repo_full_name") \
        || gh_fail "list the PRs handed back for a rework: $rows"
    # The limit comes before the fields that may be empty: read collapses
    # adjacent tabs.
    parsed=$(jq -r '.[] | [.pr, .trigger, (.rework_limit_reached | tostring),
                           (.issues | map(tostring) | join(" ")),
                           (.reply_url // ""), (.answer_problem // "")] | @tsv' <<< "$rows") \
        || gh_fail "read the PRs handed back for a rework (not a JSON list): $rows"
    while IFS=$'\t' read -r pr trigger limit issues url problem; do
        [[ -n "$pr" ]] || continue
        if [[ "$limit" == true ]]; then
            # Refused or not, none of its issues is claimed in this call.
            refuse_rework "$pr"
            # Word splitting is the point: one array element per issue.
            # shellcheck disable=SC2206
            handback_skip+=($issues)
            continue
        fi
        failed=""
        for i in $issues; do
            gh issue edit "$i" --remove-label "$HUMAN_LABEL" --add-label "$REWORK_LABEL" >/dev/null \
                || { failed="move the rework onto #$i"; break; }
        done
        if [[ -z "$failed" ]]; then
            gh pr edit "$pr" --remove-label "$HUMAN_LABEL" --remove-label "$REWORK_LABEL" >/dev/null \
                || failed="drop '$HUMAN_LABEL' and '$REWORK_LABEL' from the PR"
        fi
        if [[ -n "$failed" ]]; then
            echo "warning: skipped the rework handed back on PR #$pr: gh could not $failed; the next claim --rework retries it" >&2
            # Word splitting is the point: one array element per issue.
            # shellcheck disable=SC2206
            handback_skip+=($issues)
            continue
        fi
        if [[ "$trigger" == reply ]]; then
            echo "rework handed back on PR #$pr by the reply $url; moved to #${issues// /, #}" >&2
            [[ -z "$problem" ]] \
                || echo "warning: the reply $url is not in the card's answer format ($problem); the round takes it as free text" >&2
        else
            echo "rework handed back on PR #$pr by its '$REWORK_LABEL' label; moved to #${issues// /, #}" >&2
        fi
    done <<< "$parsed"
}

# state_label_names: the names of the repository's PR state labels, one per line.
state_label_names() {
    local listed
    listed=$(gh label list --search "$STATE_LABEL_PREFIX" --limit "$GH_FETCH_LIMIT" --json name) \
        || gh_fail "list the repository's labels"
    jq -r '.[].name' <<< "$listed" || gh_fail "read the repository's labels: $listed"
}

# ensure_state_labels: create each PR state label the repository lacks (#470,
# D4), once per run. Never --force: an existing label keeps its own colour. A
# failed create is fine when the label exists after all (a concurrent run
# created it in between).
state_labels_ensured=false
ensure_state_labels() {
    local present state name
    $state_labels_ensured && return 0
    present=$(state_label_names) || exit 1
    for state in "${PR_STATES[@]}"; do
        name="$STATE_LABEL_PREFIX$state"
        grep -qxF -- "$name" <<< "$present" && continue
        gh label create "$name" --color "${STATE_COLORS[$state]}" \
            --description "${STATE_DESCRIPTIONS[$state]}" >/dev/null && continue
        present=$(state_label_names) || exit 1
        grep -qxF -- "$name" <<< "$present" || gh_fail "create the label '$name'"
    done
    state_labels_ensured=true
}

# pr_number <pr>: the number of a .../pull/<n> URL, else the argument itself.
pr_number() {
    if [[ "$1" =~ /pull/([0-9]+)/?$ ]]; then
        echo "${BASH_REMATCH[1]}"
    else
        echo "$1"
    fi
}

# set_pr_state <pr> <state>: draft for `working`, ready for review otherwise,
# and the state's label as the only one of PR_STATES. The draft side comes
# first when entering `working` (merge blocked as early as possible) and last
# when leaving it. A failed conversion to a draft only warns (a plan without
# drafts); a failed conversion out of one is exit 1, since a draft cannot be
# merged whatever its label says (on a PR that is no draft, `gh pr ready`
# succeeds), unless the PR is no longer open: gh refuses `ready` on a closed
# or merged PR, which has nothing left to merge, so that only warns. <pr> goes
# to gh as given, so a URL keeps its own repository; the number is only for
# the messages.
set_pr_state() {
    local target="$1" pr state="$2" s viewed
    local -a edit_args=()
    pr=$(pr_number "$1")
    ensure_state_labels
    for s in "${PR_STATES[@]}"; do
        if [[ "$s" == "$state" ]]; then
            edit_args+=(--add-label "$STATE_LABEL_PREFIX$s")
        else
            edit_args+=(--remove-label "$STATE_LABEL_PREFIX$s")
        fi
    done
    if [[ "$state" == "$STATE_WORKING" ]]; then
        gh pr ready "$target" --undo >/dev/null \
            || echo "warning: could not convert PR #$pr to a draft; only its label says '$state'" >&2
    fi
    gh pr edit "$target" "${edit_args[@]}" >/dev/null \
        || gh_fail "set the state '$state' on PR #$pr"
    if [[ "$state" != "$STATE_WORKING" ]]; then
        if ! gh pr ready "$target" >/dev/null; then
            viewed=$(gh pr view "$target" --json state 2>/dev/null) || viewed=""
            viewed=$(jq -r '.state // empty' <<< "$viewed" 2>/dev/null) || viewed=""
            # Unreadable, or still open: a draft that the label calls mergeable.
            [[ -z "$viewed" || "$viewed" == "$PR_OPEN_STATE" ]] \
                && gh_fail "mark PR #$pr ready for review; it says '$state' but stays a draft"
            echo "warning: PR #$pr is no longer open; only its label says '$state'" >&2
        fi
    fi
    return 0
}

# closing_prs <N> [<only-label>]: the URL of every open PR that closes issue
# <N> of its own repository and carries <only-label>, one per line; without
# <only-label>, the PR that closes it when it is the only one (the PR a rework
# round works on). A closing reference to another repository's #<N> does not
# count.
closing_prs() {
    local listed
    listed=$(gh pr list --state open --limit "$GH_FETCH_LIMIT" --json url,labels,closingIssuesReferences) \
        || gh_fail "list the open PRs closing #$1"
    jq -r --argjson n "$1" --arg only "${2:-}" \
            '[.[] | (.url | sub("/pull/[0-9]+$"; "/issues/\($n)")) as $issue
                  | select(any((.closingIssuesReferences // [])[]; .url == $issue))] as $closing
             | if $only == "" then (if ($closing | length) == 1 then $closing[0].url else empty end)
               else ($closing[] | select([.labels[].name] | index([$only]) != null) | .url) end' <<< "$listed" \
        || gh_fail "read the open PRs closing #$1: $listed"
}

# working_prs_to_decision <N>: an escalated or failed release of issue <N>
# hands each `working` PR closing it to the human, with the same check for
# its other closing issues as a pr/rework release with a note (#470 1A).
working_prs_to_decision() {
    local prs p state
    prs=$(closing_prs "$1" "$STATE_LABEL_PREFIX$STATE_WORKING") || exit 1
    for p in $prs; do
        state=$(release_pr_state "$p" "$1" true) || exit 1
        set_pr_state "$p" "$state"
    done
}

# release_pr_state <pr> <N> <has-note>: the state a pr/rework release of
# issue <N> gives <pr>. Another open issue the PR closes in its own
# repository that still has agent-wip, or agent-rework that claim --rework
# takes (none of REWORK_SKIP_LABELS), keeps it `working` (its round is still
# to come, #470 1A); else a note, or another such issue with needs-human,
# gives `needs-decision`; else `ready`.
release_pr_state() {
    local closes i labels l pending decision="$3"
    closes=$(own_closing_issues "$1") \
        || gh_fail "read the issues PR #$(pr_number "$1") closes"
    for i in $closes; do
        [[ "$i" == "$2" ]] && continue
        labels=$(labels_of "$i") || gh_fail "read the labels of #$i"
        grep -qxF "state:OPEN" <<< "$labels" || continue
        pending=false
        if grep -qxF -- "$WIP_LABEL" <<< "$labels"; then
            pending=true
        elif grep -qxF -- "$REWORK_LABEL" <<< "$labels"; then
            pending=true
            for l in "${REWORK_SKIP_LABELS[@]}"; do
                grep -qxF -- "$l" <<< "$labels" && pending=false
            done
        fi
        if $pending; then
            echo "PR #$(pr_number "$1") stays '$STATE_WORKING': #$i, which it closes too, still has its round to come" >&2
            echo "$STATE_WORKING"
            return 0
        fi
        grep -qxF -- "$HUMAN_LABEL" <<< "$labels" && decision=true
    done
    if [[ "$decision" == true ]]; then echo "$STATE_DECISION"; else echo "$STATE_READY"; fi
}

do_claim() {
    local skip_filter priorities listed n rank triaged before after
    local -a candidates=()
    [[ "$claim_label" == "$REWORK_LABEL" ]] && promote_handbacks
    skip_filter=$(json_array "${claim_skip[@]}")
    priorities=$(json_array "${PRIORITY_LABELS[@]}")
    # One line per issue: number, rank (index of its first priority label,
    # past the end without one) and whether it has TRIAGE_LABEL.
    listed=$(gh issue list --state open --label "$claim_label" \
            --search "sort:created-asc" --limit "$GH_FETCH_LIMIT" \
            --json number,createdAt,labels \
            --jq "$priorities as \$p
                  | map(select([.labels[].name] - $skip_filter == [.labels[].name])
                        | [.labels[].name] as \$l
                        | .rank = ([\$p | to_entries[] | select(.value as \$v | \$l | index([\$v])) | .key] | first // (\$p | length))
                        | .triaged = (\$l | index([\"$TRIAGE_LABEL\"]) != null))
                  | sort_by(.rank, .createdAt, .number)
                  | .[] | \"\(.number) \(.rank) \(.triaged)\"") \
        || gh_fail "list the open '$claim_label' issues"

    # Every untriaged issue is flagged now, not only once the queue reaches it.
    while read -r n rank triaged; do
        [[ -n "$n" ]] || continue
        if $needs_priority && (( rank == ${#PRIORITY_LABELS[@]} )); then
            triage "$n" "$triaged"
        else
            candidates+=("$n")
        fi
    done <<< "$listed"

    # The +-guard keeps an empty list safe under set -u on bash < 4.4.
    for n in ${candidates[@]+"${candidates[@]}"}; do
        # A rework whose hand-back failed half-way waits for the retry.
        [[ " ${handback_skip[*]+${handback_skip[*]}} " == *" $n "* ]] && continue
        # The list may be stale: someone may have claimed it since.
        before=$(labels_of "$n") || gh_fail "read the labels of #$n"
        claimable "$before" || continue
        if $needs_priority && ! prioritized "$before"; then
            continue
        fi
        # An issue-side agent-rework whose PR had its rework rounds (#508).
        if [[ "$claim_label" == "$REWORK_LABEL" ]] && capped_rework "$n"; then
            continue
        fi

        gh issue edit "$n" --add-label "$WIP_LABEL" >/dev/null \
            || gh_fail "add '$WIP_LABEL' to #$n"

        after=$(labels_of "$n") || gh_fail "re-read the labels of #$n after claiming it"
        # Our own agent-wip is expected now; judge the rest.
        if claimable "$(grep -vxF -- "$WIP_LABEL" <<< "$after")" \
                && { ! $needs_priority || prioritized "$after"; }; then
            # A rework runs on the only open PR closing the issue (rework.md
            # R1): make it a draft first (#470). In a subshell, so a gh
            # failure there returns here to undo the claim.
            if [[ "$claim_label" == "$REWORK_LABEL" ]] \
                    && ! ( prs=$(closing_prs "$n") || exit 1
                           for p in $prs; do set_pr_state "$p" "$STATE_WORKING"; done ); then
                gh issue edit "$n" --remove-label "$WIP_LABEL" >/dev/null \
                    || echo "warning: could not drop '$WIP_LABEL' from #$n again" >&2
                gh_fail "put the PR of #$n in the state '$STATE_WORKING'; #$n is not claimed"
            fi
            echo "$n"
            return 0
        fi
        echo "lost #$n while claiming it (its labels changed); releasing it" >&2
        gh issue edit "$n" --remove-label "$WIP_LABEL" >/dev/null \
            || gh_fail "drop '$WIP_LABEL' from #$n after a lost race"
    done
    return 0
}

# comment <N> <body-file>
comment() {
    gh issue comment "$1" --body-file "$2" >/dev/null || gh_fail "comment on #$1"
}

do_release() {
    local body labels edit_args what state has_note=false
    body=$(mktemp)
    # Expanded now: the EXIT trap fires after this local is gone (set -u).
    trap "rm -f '$body'" EXIT
    edit_args=(--remove-label "$WIP_LABEL")

    case "$outcome" in
        pr|rework)
            [[ -n "$message_file" ]] && has_note=true
            # A command substitution: its gh_fail exits only the subshell.
            state=$(release_pr_state "$pr_url" "$issue" "$has_note") || exit 1
            set_pr_state "$pr_url" "$state"
            if [[ "$outcome" == pr ]]; then
                edit_args+=(--remove-label "$READY_LABEL" --add-label "$PR_LABEL")
                what="opened $pr_url for this issue"
            else
                edit_args+=(--remove-label "$REWORK_LABEL" --add-label "$PR_LABEL")
                what="reworked $pr_url; the round is listed in its last \"Queue runner: rework round\" comment on the PR"
            fi
            {
                printf '%s\nQueue runner %s.\n\n' "$COMMENT_MARKER" "$what"
                if [[ -n "$message_file" ]]; then
                    edit_args+=(--add-label "$HUMAN_LABEL")
                    printf 'It needs a human before it can be merged; it has `%s`.\n\n' "$HUMAN_LABEL"
                    cat "$message_file"
                    echo
                fi
                echo "$tokens_line"
            } > "$body"
            comment "$issue" "$body"
            ;;
        escalated)
            labels=$(labels_of "$issue") || gh_fail "read the labels of #$issue"
            working_prs_to_decision "$issue"
            if ! grep -qxF -- "$HUMAN_LABEL" <<< "$labels"; then
                echo "warning: #$issue was released as escalated but had no '$HUMAN_LABEL'; adding it" >&2
                edit_args+=(--add-label "$HUMAN_LABEL")
            fi
            # Not an answer to the escalation: /refine skips this marker.
            printf '%s\nQueue runner released this issue as escalated; it waits for a human.\n\n%s\n' \
                "$COMMENT_MARKER" "$tokens_line" > "$body"
            comment "$issue" "$body"
            ;;
        failed)
            labels=$(labels_of "$issue") || gh_fail "read the labels of #$issue"
            working_prs_to_decision "$issue"
            {
                echo "$COMMENT_MARKER"
                if grep -qxF -- "$FAILED_LABEL" <<< "$labels"; then
                    edit_args+=(--add-label "$HUMAN_LABEL")
                    echo "## Queue runner: second failure, needs a human"
                    echo
                    echo "The runner failed on this issue twice. It now has \`$HUMAN_LABEL\` and will not be claimed again until a human removes that label."
                else
                    edit_args+=(--add-label "$FAILED_LABEL")
                    echo "## Queue runner: run failed"
                    echo
                    echo "The issue is back in the queue with \`$FAILED_LABEL\` for one retry. A second failure adds \`$HUMAN_LABEL\`."
                fi
                echo
                cat "$message_file"
                echo
                echo "$tokens_line"
            } > "$body"
            comment "$issue" "$body"
            ;;
    esac

    gh issue edit "$issue" "${edit_args[@]}" >/dev/null \
        || gh_fail "update the labels of #$issue"
    # For a release an unwritable log is only a warning.
    log_run || true
}

# join_tab <field>...: the fields joined by tabs; empty fields are kept.
join_tab() {
    local IFS=$'\t'
    echo "$*"
}

# prefixed_token_columns <prefix>: the token column names with a prefix, one
# per line, derived from TOKEN_KEYS so the groups cannot drift apart.
prefixed_token_columns() {
    local key
    for key in "${TOKEN_KEYS[@]}" "$AGENTS_KEY"; do
        printf '%s%s\n' "$1" "$key"
    done
}

# log_run: one row in the run log, the header first when the file is new. A
# log from before the session column (#251) or the review columns (#297) gets
# its header extended; its old rows keep their nine or ten fields, so a
# nine-field row never matches a session. Returns 1, after a warning, when the
# log cannot be written.
log_run() {
    local row header first header_v1 header_v2 tmp
    local -a review_names fix_names
    mapfile -t review_names < <(prefixed_token_columns "$REVIEW_PREFIX")
    mapfile -t fix_names < <(prefixed_token_columns "$FIX_PREFIX")
    row=$(join_tab "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$issue" "$outcome" "${pr_url:-}" \
        "${token_columns[@]}" "$SESSION_ID" \
        "$review" "$review_final" "$review_findings" \
        "${review_token_columns[@]}" "${fix_token_columns[@]}")
    header_v1=$(join_tab date issue outcome pr_url "${TOKEN_KEYS[@]}" "$AGENTS_KEY")
    header_v2=$(join_tab "$header_v1" "$SESSION_COLUMN")
    header=$(join_tab "$header_v2" "${REVIEW_COLUMNS[@]}" "${review_names[@]}" "${fix_names[@]}")
    {
        mkdir -p "$(dirname "$RUNS_LOG")" &&
        if [[ ! -s "$RUNS_LOG" ]]; then
            printf '%s\n' "$header" > "$RUNS_LOG"
        elif first=$(head -1 "$RUNS_LOG") && [[ "$first" == "$header_v1" || "$first" == "$header_v2" ]]; then
            tmp=$(mktemp "$RUNS_LOG.XXXXXX") &&
            { printf '%s\n' "$header"; tail -n +2 "$RUNS_LOG"; } > "$tmp" &&
            # Copied back, not moved: the log keeps its own mode.
            cat "$tmp" > "$RUNS_LOG" && rm -f "$tmp"
        fi &&
        printf '%s\n' "$row" >> "$RUNS_LOG"
    } 2>/dev/null || { echo "warning: could not append to the run log '$RUNS_LOG'" >&2; return 1; }
}

case "$command" in
    claim) do_claim ;;
    release) do_release ;;
    pr-state) set_pr_state "$pr_arg" "$state_arg" ;;
    log-runner) log_run || exit 1 ;;
esac
