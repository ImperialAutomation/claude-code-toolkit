#!/bin/bash
# Tests for queue-claim.sh.
#
# Usage:
#   bin/tests/test-queue-claim.sh
#
# Only `gh` is a stub, put first on PATH. It keeps a tiny issue tracker in
# $STUB/issues/<N>/: `labels` (one per line), `created` (ISO date) and `state`
# (OPEN when absent). It answers the four calls queue-claim.sh makes:
#   gh issue list ... --label <L> ... --json ...   open issues with label <L>
#       (agent-ready, or agent-rework for claim --rework) as JSON, NEWEST
#       first on purpose (the script must sort);
#   gh issue view <N> --json state,labels
#   gh issue edit <N> [--add-label X]... [--remove-label X]...
#   gh issue comment <N> --body-file <file>   appended to $STUB/comments/<N>
# PRs live in $STUB/prs/<P>/ (`labels`, `closes`, `draft` when a draft) for
# `gh pr list|view|edit|ready [--undo]`, and `gh pr comment` appends to the
# PR's comments.json (what `gh api .../comments` returns); the repository's labels in
# $STUB/repo-labels for `gh label list|create`.
# Races are simulated with hooks: $STUB/after-list runs after a list call,
# $STUB/after-claim-<N> after agent-wip is added to <N>. $STUB/fail-<cmd>
# (list, view, edit, comment) makes that call fail; $STUB/fail-pr-remove-<label>
# only a `gh pr edit` that removes <label>. Every call is logged as
# `<cwd>|<args>` to $STUB/calls.
#
# Hermetic: $HOME is a temp dir, the run log goes to $QUEUE_RUNS_LOG in the
# temp dir, and no real `gh` or network is reached.
#
# When adding a case, check it actually constrains the script: break the rule
# in queue-claim.sh, confirm THIS test goes red, then revert.

set -uo pipefail

SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
QC="${SCRIPT_UNDER_TEST:-$SCRIPT_DIR/../queue-claim.sh}"

if [[ ! -f "$QC" ]]; then
    echo "script not found: $QC" >&2
    exit 1
fi

T=$(mktemp -d)
trap 'rm -rf "$T"' EXIT
PASS=0; FAIL=0

check() { # name expected actual
    if [[ "$2" == "$3" ]]; then echo "  PASS: $1"; PASS=$((PASS+1))
    else echo "  FAIL: $1 (expected '$2', got '$3')"; FAIL=$((FAIL+1)); fi
}

contains() { # haystack needle -> yes/no
    case "$1" in *"$2"*) echo yes ;; *) echo no ;; esac
}

export HOME="$T/home"
mkdir -p "$HOME"

# gh stub
STUB="$T/stub"
mkdir -p "$STUB/bin"
cat > "$STUB/bin/gh" <<'EOF'
#!/bin/bash
echo "$PWD|$*" >> "$STUB/calls"
I="$STUB/issues"
has_label() { [[ -f "$I/$1/labels" ]] && grep -qxF -- "$2" "$I/$1/labels"; }
labels_json() { # <N>
    if [[ -s "$I/$1/labels" ]]; then
        jq -R '{name: .}' "$I/$1/labels" | jq -s .
    else
        echo '[]'
    fi
}
state_of() { cat "$I/$1/state" 2>/dev/null || echo OPEN; }
P="$STUB/prs"
file_labels_json() { # <labels-file>
    if [[ -s "$1" ]]; then jq -R '{name: .}' "$1" | jq -s .; else echo '[]'; fi
}
pr_json() { # <P>: the PR as gh pr list/view shows it
    local c
    # A `closes` line is <N> or <owner/repo>#<N>; no file: null.
    if [[ -f "$P/$1/closes" ]]; then
        c=$(jq -R 'select(length > 0) | (if test("#") then split("#") else ["o/r", .] end) as $r
                | {number: ($r[1] | tonumber), url: "https://github.com/\($r[0])/issues/\($r[1])"}' \
                "$P/$1/closes" | jq -s .)
    else
        c=null
    fi
    jq -n --argjson n "$1" --argjson l "$(file_labels_json "$P/$1/labels")" --argjson c "$c" \
        --arg s "$(cat "$P/$1/state" 2>/dev/null || echo OPEN)" \
        '{number: $n, url: "https://github.com/o/r/pull/\($n)", state: $s, labels: $l, closingIssuesReferences: $c}'
}
case "$1" in
    repo)
        echo "o/r"; exit 0 ;;
    api)
        shift
        [[ -e "$STUB/fail-api" ]] && { echo "gh: network down" >&2; exit 1; }
        path=""
        for a in "$@"; do [[ "$a" == repos/* ]] && path="$a"; done
        case "$path" in
            repos/o/r/issues/*/comments*)
                n=${path#repos/o/r/issues/}; n=${n%%/*}
                if [[ -f "$P/$n/comments.json" ]]; then cat "$P/$n/comments.json"
                elif [[ -f "$I/$n/comments.json" ]]; then cat "$I/$n/comments.json"
                else echo '[]'; fi ;;
            repos/o/r/issues\?*)
                want=${path#*labels=}; want=${want%%&*}
                out='[]'
                for d in $(ls "$I" 2>/dev/null); do
                    [[ "$(state_of "$d")" == "OPEN" ]] || continue
                    ok=true
                    for l in ${want//,/ }; do has_label "$d" "$l" || ok=false; done
                    $ok || continue
                    out=$(jq --argjson n "$d" --argjson l "$(labels_json "$d")" \
                        '. + [{number: $n, labels: $l}]' <<< "$out")
                done
                echo "$out" ;;
            *) echo "unexpected gh api call: $*" >&2; exit 1 ;;
        esac
        exit 0 ;;
    pr)
        cmd="$2"; shift 2
        [[ -e "$STUB/fail-pr-$cmd" ]] && { echo "gh: network down" >&2; exit 1; }
        case "$cmd" in
            list)
                out='[]'
                for p in $(ls "$P" 2>/dev/null); do
                    [[ "$(cat "$P/$p/state" 2>/dev/null || echo OPEN)" == "OPEN" ]] || continue
                    out=$(jq --argjson pr "$(pr_json "$p")" '. + [$pr]' <<< "$out")
                done
                echo "$out" ;;
            view)
                [[ "$1" == */pull/* && "$1" != https://github.com/o/r/pull/* ]] && { echo "PR of another repo: $1" >&2; exit 1; }
                p="${1##*/}"
                [[ -d "$P/$p" ]] || { echo "no PR $p" >&2; exit 1; }
                pr_json "$p" ;;
            edit)
                # A .../pull/<n> URL of this repository, or a number.
                [[ "$1" == */pull/* && "$1" != https://github.com/o/r/pull/* ]] && { echo "PR of another repo: $1" >&2; exit 1; }
                p="${1##*/}"; shift
                [[ -d "$P/$p" ]] || { echo "no PR $p" >&2; exit 1; }
                [[ -e "$STUB/fail-pr-edit-$p" ]] && { echo "gh: HTTP 422" >&2; exit 1; }
                while [[ $# -gt 0 ]]; do
                    case "$1" in
                        --add-label) grep -qxF -- "$2" "$P/$p/labels" || echo "$2" >> "$P/$p/labels"; shift 2 ;;
                        --remove-label) [[ -e "$STUB/fail-pr-remove-$2" ]] && { echo "gh: HTTP 422" >&2; exit 1; }
                                        grep -vxF -- "$2" "$P/$p/labels" > "$P/$p/labels.new"
                                        mv "$P/$p/labels.new" "$P/$p/labels"; shift 2 ;;
                        *) echo "unexpected pr edit arg: $1" >&2; exit 1 ;;
                    esac
                done ;;
            ready)
                [[ "$1" == */pull/* && "$1" != https://github.com/o/r/pull/* ]] && { echo "PR of another repo: $1" >&2; exit 1; }
                p="${1##*/}"; shift
                [[ -d "$P/$p" ]] || { echo "no PR $p" >&2; exit 1; }
                # Like gh: a closed or merged PR is refused.
                [[ "$(cat "$P/$p/state" 2>/dev/null || echo OPEN)" == "OPEN" ]] \
                    || { echo "Pull request #$p is closed. Only draft pull requests can be marked as \"ready for review\"" >&2; exit 1; }
                if [[ "${1:-}" == "--undo" ]]; then touch "$P/$p/draft"; else rm -f "$P/$p/draft"; fi ;;
            comment)
                # Added to the PR's comments.json, created now, as GitHub does.
                p="${1##*/}"; shift
                [[ -d "$P/$p" ]] || { echo "no PR $p" >&2; exit 1; }
                [[ "$1" == "--body-file" && -f "$2" ]] || { echo "pr comment needs --body-file" >&2; exit 1; }
                f="$P/$p/comments.json"
                [[ -f "$f" ]] || echo '[]' > "$f"
                jq --rawfile b "$2" --arg c "$(date -u +%Y-%m-%dT%H:%M:%SZ)" --argjson p "$p" \
                    '. + [{id: ((map(.id) | max // 0) + 1), created_at: $c, updated_at: $c,
                           html_url: "https://github.com/o/r/pull/\($p)#issuecomment-\((map(.id) | max // 0) + 1)",
                           user: {login: "jan", type: "User"}, body: $b}]' "$f" > "$f.new" \
                    && mv "$f.new" "$f" ;;
            *) echo "unexpected gh pr call: $cmd $*" >&2; exit 1 ;;
        esac
        exit 0 ;;
    label)
        cmd="$2"; shift 2
        [[ -e "$STUB/fail-label-$cmd" ]] && { echo "gh: network down" >&2; exit 1; }
        touch "$STUB/repo-labels"
        case "$cmd" in
            list) file_labels_json "$STUB/repo-labels" ;;
            create) grep -qxF -- "$1" "$STUB/repo-labels" && { echo "label already exists" >&2; exit 1; }
                    # A concurrent run creates it first.
                    [[ -e "$STUB/race-label-create" ]] && { echo "$1" >> "$STUB/repo-labels"; echo "label already exists" >&2; exit 1; }
                    echo "$1" >> "$STUB/repo-labels" ;;
            *) echo "unexpected gh label call: $cmd $*" >&2; exit 1 ;;
        esac
        exit 0 ;;
esac
[[ "$1" == "issue" ]] || { echo "unexpected gh call: $*" >&2; exit 1; }
cmd="$2"; shift 2
[[ -e "$STUB/fail-$cmd" ]] && { echo "gh: network down" >&2; exit 1; }
# --jq: gh applies the filter itself and prints raw strings, like jq -r.
filter="."
args=("$@")
for ((i = 0; i < ${#args[@]}; i++)); do
    [[ "${args[i]}" == "--jq" ]] && filter="${args[i + 1]}"
done
if [[ "$filter" != "." && ( "$cmd" == "list" || "$cmd" == "view" ) ]]; then
    "$0" issue "$cmd" "${args[@]/--jq/--no-jq}" | jq -r "$filter"
    exit "${PIPESTATUS[0]}"
fi
case "$cmd" in
    list)
        want=""
        for ((i = 0; i < ${#args[@]}; i++)); do
            [[ "${args[i]}" == "--label" ]] && want="${args[i + 1]}"
        done
        [[ -n "$want" ]] || { echo "list without --label" >&2; exit 1; }
        out='[]'
        # newest first, like gh's default order
        for d in $(ls "$I" 2>/dev/null); do
            [[ "$(state_of "$d")" == "OPEN" ]] && has_label "$d" "$want" || continue
            out=$(jq --argjson n "$d" --arg c "$(cat "$I/$d/created")" \
                    --argjson l "$(labels_json "$d")" \
                    '. + [{number: $n, createdAt: $c, labels: $l}]' <<< "$out")
        done
        jq 'sort_by(.createdAt) | reverse' <<< "$out"
        [[ -x "$STUB/after-list" ]] && "$STUB/after-list"
        ;;
    view)
        n="$1"
        [[ -d "$I/$n" ]] || { echo "no issue $n" >&2; exit 1; }
        jq -n --arg s "$(state_of "$n")" --argjson l "$(labels_json "$n")" \
            '{state: $s, labels: $l}'
        ;;
    edit)
        n="$1"; shift
        [[ -d "$I/$n" ]] || { echo "no issue $n" >&2; exit 1; }
        touch "$I/$n/labels"
        claimed=false
        while [[ $# -gt 0 ]]; do
            case "$1" in
                --add-label)
                    has_label "$n" "$2" || echo "$2" >> "$I/$n/labels"
                    [[ "$2" == "agent-wip" ]] && claimed=true
                    shift 2 ;;
                --remove-label)
                    grep -vxF -- "$2" "$I/$n/labels" > "$I/$n/labels.new"
                    mv "$I/$n/labels.new" "$I/$n/labels"
                    shift 2 ;;
                *) echo "unexpected edit arg: $1" >&2; exit 1 ;;
            esac
        done
        $claimed && [[ -x "$STUB/after-claim-$n" ]] && "$STUB/after-claim-$n"
        ;;
    comment)
        n="$1"
        [[ "$2" == "--body-file" && -f "$3" ]] || { echo "comment needs --body-file" >&2; exit 1; }
        mkdir -p "$STUB/comments"
        { cat "$3"; echo "----"; } >> "$STUB/comments/$n"
        ;;
    *) echo "unexpected gh issue call: $cmd $*" >&2; exit 1 ;;
esac
exit 0
EOF
chmod +x "$STUB/bin/gh"
export STUB
export PATH="$STUB/bin:$PATH"

export QUEUE_RUNS_LOG="$T/queue-runs.tsv"
export CLAUDE_CODE_SESSION_ID="sess-1"
# The release tests name PRs 77 and 78 (closing no issue); `release pr|rework`
# sets their state, so they exist in every fixture.
reset_stub() {
    rm -rf "$STUB/issues" "$STUB/prs" "$STUB/comments" "$STUB"/after-* "$STUB"/fail-* "$STUB/calls" \
        "$STUB/repo-labels" "$QUEUE_RUNS_LOG"
    mkdir -p "$STUB/issues"
    pr 77 ""; pr 78 ""
}
# pr <P> <closes> [label...]: an open PR closing the comma-separated issues
pr() {
    local p="$1" closes="$2"; shift 2
    mkdir -p "$STUB/prs/$p"
    tr ',' '\n' <<< "$closes" > "$STUB/prs/$p/closes"
    : > "$STUB/prs/$p/labels"
    local l; for l in "$@"; do echo "$l" >> "$STUB/prs/$p/labels"; done
    echo '[]' > "$STUB/prs/$p/comments.json"
}
pr_labels() { sort "$STUB/prs/$1/labels" 2>/dev/null | tr '\n' ' ' | sed 's/ $//'; }
pr_draft() { [[ -e "$STUB/prs/$1/draft" ]] && echo yes || echo no; }
draft_pr() { touch "$STUB/prs/$1/draft"; }
repo_labels() { sort "$STUB/repo-labels" 2>/dev/null | tr '\n' ' ' | sed 's/ $//'; }
STATE_LABELS=(queue:needs-decision queue:ready queue:working)
# add_comment <json-file> <id> <created> <updated> <user-type> <body>
add_comment() {
    [[ -f "$1" ]] || echo '[]' > "$1"
    jq --argjson id "$2" --arg c "$3" --arg u "$4" --arg t "$5" --arg b "$6" \
        '. + [{id: $id, html_url: "https://github.com/o/r/pull/42#issuecomment-\($id)",
               created_at: $c, updated_at: $u, user: {login: "jan", type: $t}, body: $b}]' \
        "$1" > "$1.new" && mv "$1.new" "$1"
}
pr_comment() { add_comment "$STUB/prs/$1/comments.json" "${@:2}"; }
issue_api_comment() { add_comment "$STUB/issues/$1/comments.json" "${@:2}"; }
# issue <N> <created-date> [label...]
issue() {
    local n="$1" c="$2"; shift 2
    mkdir -p "$STUB/issues/$n"
    echo "${c}T10:00:00Z" > "$STUB/issues/$n/created"
    : > "$STUB/issues/$n/labels"
    local l; for l in "$@"; do echo "$l" >> "$STUB/issues/$n/labels"; done
}
labels_of() { sort "$STUB/issues/$1/labels" 2>/dev/null | tr '\n' ' ' | sed 's/ $//'; }
has() { grep -qxF -- "$2" "$STUB/issues/$1/labels" && echo yes || echo no; }
comments_of() { cat "$STUB/comments/$1" 2>/dev/null; }
hook() { # hook <name> <script body>
    printf '#!/bin/bash\n%s\n' "$2" > "$STUB/$1"; chmod +x "$STUB/$1"
}

R="$T/repo"
mkdir -p "$R"
MSG="$T/failure.md"
printf 'CI red on test-foo.sh\nTried: two fixes\n' > "$MSG"
# The --json output of agent-tokens.py, numbers from #254's example.
TOK="$T/tokens.json"
cat > "$TOK" <<'EOF'
{"agent_id": "a1", "totals": {"input_tokens": 42, "cache_creation_input_tokens": 94872, "cache_read_input_tokens": 1470008, "output_tokens": 14878}, "agents": 3, "models": ["claude-opus-5-5"], "summary": "in 0.0k / cw 95k / cr 1.47M / out 15k, 3 agents"}
EOF
TOK_LINE="tokens: in 0.0k / cw 95k / cr 1.47M / out 15k, 3 agents"
TSV_HEADER_V1=$'date\tissue\toutcome\tpr_url\tinput_tokens\tcache_creation_input_tokens\tcache_read_input_tokens\toutput_tokens\tagents'
TSV_HEADER_V2="$TSV_HEADER_V1"$'\tsession'
# Written out by hand on purpose: the script derives them from TOKEN_KEYS.
REVIEW_HEADER=$'review\treview_final\treview_findings\treview_input_tokens\treview_cache_creation_input_tokens\treview_cache_read_input_tokens\treview_output_tokens\treview_agents\tfix_input_tokens\tfix_cache_creation_input_tokens\tfix_cache_read_input_tokens\tfix_output_tokens\tfix_agents'
TSV_HEADER="$TSV_HEADER_V2"$'\t'"$REVIEW_HEADER"
# The 13 review columns of a release without review options: all empty.
NO_REVIEW=$'\t\t\t\t\t\t\t\t\t\t\t\t'
# Columns 2 to 10 (issue to session) and 11 on (the review columns).
log_rows() { tail -n +2 "$QUEUE_RUNS_LOG" 2>/dev/null | cut -f2-10; }
review_rows() { tail -n +2 "$QUEUE_RUNS_LOG" 2>/dev/null | cut -f11-; }
log_lines() { wc -l < "$QUEUE_RUNS_LOG" 2>/dev/null | tr -d ' ' || echo 0; }

# Plain claim only takes an issue with a priority label (#309); fixtures that
# are not about priority all get this one.
P="priority:medium"

OUT=""; RC=0; ERR=""
run() { OUT=$(bash "$QC" --repo "$R" "$@" 2>"$T/stderr"); RC=$?; ERR=$(cat "$T/stderr"); }

echo "== 0. --help =="
reset_stub
OUT=$(bash "$QC" --help 2>/dev/null); RC=$?
check "--help exits 0" "0" "$RC"
check "--help prints usage" "yes" "$(contains "$OUT" "sage")"
check "--help names agent-failed" "yes" "$(contains "$OUT" "agent-failed")"
check "--help names agent-pr" "yes" "$(contains "$OUT" "agent-pr")"
check "--help names agent-rework" "yes" "$(contains "$OUT" "agent-rework")"
check "--help names the rework cap (#508)" "yes yes" \
    "$(contains "$OUT" "REWORK_ROUND_LIMIT") $(contains "$OUT" "merge, close or take over by hand")"
check "--help names claim --rework" "yes" "$(contains "$OUT" "claim --rework")"
check "--help names release rework" "yes" "$(contains "$OUT" "rework <url>")"
check "--help names --tokens" "yes" "$(contains "$OUT" "--tokens")"
check "--help names QUEUE_RUNS_LOG" "yes" "$(contains "$OUT" "QUEUE_RUNS_LOG")"
check "--help names log-runner" "yes" "$(contains "$OUT" "log-runner")"
for opt in --review --review-final --review-findings --review-tokens --fix-tokens; do
    check "--help names $opt" "yes" "$(contains "$OUT" "$opt ")"
done
check "--help calls no gh" "no" "$([[ -e "$STUB/calls" ]] && echo yes || echo no)"

echo "== 1. empty queue =="
reset_stub
run claim
check "empty: exit 0" "0" "$RC"
check "empty: prints nothing" "" "$OUT"
check "empty: no edit" "no" "$(contains "$(cat "$STUB/calls")" "issue edit")"
issue 7 2026-01-01 bug
run claim
check "no agent-ready issue: prints nothing" "" "$OUT"
check "no agent-ready issue: untouched" "bug" "$(labels_of 7)"

echo "== 2. oldest first =="
reset_stub
issue 5 2026-01-03 agent-ready "$P"
issue 3 2026-01-02 agent-ready "$P"
issue 9 2026-01-01 agent-ready "$P"
run claim
check "oldest: exit 0" "0" "$RC"
check "oldest: prints the oldest (by creation date)" "9" "$OUT"
check "oldest: claimed with agent-wip" "yes" "$(has 9 agent-wip)"
check "oldest: newer issue untouched" "no" "$(has 5 agent-wip)"
check "oldest: newer issue untouched (2)" "no" "$(has 3 agent-wip)"
calls=$(cat "$STUB/calls")
check "gh ran in the --repo directory" "yes" "$(contains "$calls" "$R|")"
check "gh listed open issues" "yes" "$(contains "$calls" "--state open")"

echo "== 2b. priority first (#309) =="
reset_stub
issue 1 2026-01-01 agent-ready priority:medium
issue 2 2026-01-02 agent-ready priority:high
run claim
check "priority: a newer high beats an older medium" "2" "$OUT"
check "priority: the medium one untouched" "no" "$(has 1 agent-wip)"

reset_stub
issue 1 2026-01-01 agent-ready priority:low
issue 2 2026-01-02 agent-ready priority:medium
issue 3 2026-01-03 agent-ready priority:high
issue 4 2026-01-04 agent-ready priority:critical
run claim
check "priority: critical first" "4" "$OUT"
run claim
check "priority: then high" "3" "$OUT"
run claim
check "priority: then medium" "2" "$OUT"
run claim
check "priority: low last" "1" "$OUT"

reset_stub
issue 5 2026-01-03 agent-ready priority:high
issue 9 2026-01-01 agent-ready priority:high
issue 7 2026-01-02 agent-ready priority:low
run claim
check "priority: oldest first within one priority" "9" "$OUT"

echo "== 2c. no priority label: needs-triage, not claimed (#309) =="
reset_stub
issue 1 2026-01-01 agent-ready
issue 2 2026-01-02 agent-ready priority:low
run claim
check "untriaged: exit 0" "0" "$RC"
check "untriaged: the prioritized issue is claimed" "2" "$OUT"
check "untriaged: not claimed" "no" "$(has 1 agent-wip)"
check "untriaged: gets needs-triage" "agent-ready needs-triage" "$(labels_of 1)"
check "untriaged: stderr names it" "yes" "$(contains "$ERR" "#1")"

reset_stub
issue 1 2026-01-01 agent-ready
issue 2 2026-01-02 agent-ready needs-triage
run claim
check "only untriaged: prints nothing" "" "$OUT"
check "only untriaged: exit 0" "0" "$RC"
check "only untriaged: #1 gets needs-triage" "agent-ready needs-triage" "$(labels_of 1)"
check "only untriaged: #2 keeps its single needs-triage" "agent-ready needs-triage" "$(labels_of 2)"
check "only untriaged: no edit on an issue that already has needs-triage" "no" \
    "$(contains "$(cat "$STUB/calls")" "issue edit 2 ")"

reset_stub
issue 1 2026-01-01 agent-ready needs-triage priority:high
run claim
check "priority and needs-triage: claimed" "1" "$OUT"
check "priority and needs-triage: needs-triage left alone" "yes" "$(has 1 needs-triage)"

reset_stub
issue 1 2026-01-01 agent-ready
touch "$STUB/fail-edit"
run claim
check "needs-triage edit fails: exit 1" "1" "$RC"
check "needs-triage edit fails: nothing on stdout" "" "$OUT"

reset_stub
issue 3 2026-01-01 agent-ready "$P"
# A human drops the priority while we add agent-wip.
hook after-claim-3 "sed -i '/^priority:/d' \"\$STUB/issues/3/labels\""
run claim
check "priority removed while claiming: prints nothing" "" "$OUT"
check "priority removed while claiming: no claim left" "no" "$(has 3 agent-wip)"

echo "== 3. skip filters =="
reset_stub
issue 1 2026-01-01 agent-ready agent-wip
issue 2 2026-01-02 agent-ready needs-human
issue 3 2026-01-03 agent-ready epic
issue 4 2026-01-04 enhancement
issue 5 2026-01-05 agent-ready agent-failed agent-wip
issue 6 2026-01-06 agent-ready agent-failed "$P"
issue 8 2026-01-08 agent-ready "$P"
run claim
check "filters: claims the first claimable one" "6" "$OUT"
check "filters: agent-wip issue keeps its single claim" "agent-ready agent-wip" "$(labels_of 1)"
check "filters: needs-human issue not claimed" "no" "$(has 2 agent-wip)"
check "filters: epic not claimed" "no" "$(has 3 agent-wip)"
check "filters: issue without agent-ready not claimed" "no" "$(has 4 agent-wip)"
check "filters: an agent-failed issue IS claimable (retry)" "yes" "$(has 6 agent-wip)"
check "filters: newer issue untouched" "no" "$(has 8 agent-wip)"

reset_stub
issue 1 2026-01-01 agent-ready epic
issue 2 2026-01-02 agent-ready epic needs-human
run claim
check "only epics: nothing claimed" "" "$OUT"
check "only epics: exit 0" "0" "$RC"

reset_stub
issue 1 2026-01-01 agent-ready
echo CLOSED > "$STUB/issues/1/state"
run claim
check "closed issue: nothing claimed" "" "$OUT"

echo "== 4. lost race before the claim =="
reset_stub
issue 3 2026-01-01 agent-ready "$P"
issue 4 2026-01-02 agent-ready "$P"
# Another runner claims #3 between our list and our edit.
hook after-list "echo agent-wip >> \"\$STUB/issues/3/labels\""
run claim
check "race before: exit 0" "0" "$RC"
check "race before: claims the next issue" "4" "$OUT"
check "race before: the other runner keeps its claim on #3" "yes" "$(has 3 agent-wip)"
check "race before: #4 claimed" "yes" "$(has 4 agent-wip)"

echo "== 5. lost race after the claim =="
reset_stub
issue 3 2026-01-01 agent-ready "$P"
issue 4 2026-01-02 agent-ready "$P"
# While we add agent-wip, #3 is escalated by someone else.
hook after-claim-3 "echo needs-human >> \"\$STUB/issues/3/labels\""
run claim
check "race after: claims the next issue" "4" "$OUT"
check "race after: #3 released again" "no" "$(has 3 agent-wip)"
check "race after: #3 keeps needs-human" "yes" "$(has 3 needs-human)"
check "race after: #4 claimed" "yes" "$(has 4 agent-wip)"

reset_stub
issue 3 2026-01-01 agent-ready "$P"
hook after-claim-3 "echo epic >> \"\$STUB/issues/3/labels\""
run claim
check "every candidate lost: prints nothing" "" "$OUT"
check "every candidate lost: exit 0" "0" "$RC"
check "every candidate lost: no claim left behind" "no" "$(has 3 agent-wip)"

echo "== 6. gh fails during claim =="
reset_stub
issue 3 2026-01-01 agent-ready
touch "$STUB/fail-list"
run claim
check "list fails: exit 1" "1" "$RC"
check "list fails: nothing on stdout" "" "$OUT"
check "list fails: gh's error on stderr" "yes" "$(contains "$ERR" "network down")"

reset_stub
issue 3 2026-01-01 agent-ready "$P"
touch "$STUB/fail-edit"
run claim
check "edit fails: exit 1" "1" "$RC"
check "edit fails: nothing on stdout" "" "$OUT"

echo "== 7. release pr =="
reset_stub
issue 3 2026-01-01 agent-ready agent-wip
run release 3 pr https://github.com/o/r/pull/77
check "pr: exit 0" "0" "$RC"
check "pr: agent-wip and agent-ready swapped for agent-pr" "agent-pr" "$(labels_of 3)"
check "pr: comment links the PR" "yes" "$(contains "$(comments_of 3)" "https://github.com/o/r/pull/77")"
check "pr without --tokens: comment says tokens: unknown" "yes" "$(contains "$(comments_of 3)" "tokens: unknown")"
check "pr without --tokens: log header written" "$TSV_HEADER" "$(head -1 "$QUEUE_RUNS_LOG" 2>/dev/null)"
check "pr without --tokens: one row, unknown totals" \
    $'3\tpr\thttps://github.com/o/r/pull/77\tunknown\tunknown\tunknown\tunknown\tunknown\tsess-1' "$(log_rows)"
check "log row starts with an ISO date" "yes" \
    "$(tail -1 "$QUEUE_RUNS_LOG" | cut -f1 | grep -qE '^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9:]{8}Z$' && echo yes || echo no)"

reset_stub
issue 3 2026-01-01 agent-ready agent-wip
run --tokens "$TOK" release 3 pr https://github.com/o/r/pull/77
check "pr with --tokens: exit 0" "0" "$RC"
check "pr with --tokens: comment carries the totals" "yes" "$(contains "$(comments_of 3)" "$TOK_LINE")"
check "pr with --tokens: no 'unknown' in the comment" "no" "$(contains "$(comments_of 3)" "tokens: unknown")"
check "pr with --tokens: one row with the totals" \
    $'3\tpr\thttps://github.com/o/r/pull/77\t42\t94872\t1470008\t14878\t3\tsess-1' "$(log_rows)"
issue 4 2026-01-02 agent-ready agent-wip
run --tokens "$TOK" release 4 pr https://github.com/o/r/pull/78
check "second release: header only once, one row per release" "3" "$(log_lines)"
check "second release: header is still the first line" "1" "$(grep -c "^date" "$QUEUE_RUNS_LOG")"
run claim
check "pr: no later iteration claims it (would open a second PR)" "" "$OUT"

echo "== 7b. release pr with a message: needs-human, PR kept =="
reset_stub
issue 3 2026-01-01 agent-ready agent-wip
NOTE="$T/review-error.md"
printf 'review not posted (files: no token for o/r)\n' > "$NOTE"
run --tokens "$TOK" --review error release 3 pr https://github.com/o/r/pull/77 "$NOTE"
check "pr+message: exit 0" "0" "$RC"
check "pr+message: agent-pr and needs-human, agent-wip dropped" "agent-pr needs-human" "$(labels_of 3)"
check "pr+message: one queue-runner comment" "1" "$(grep -c '^<!-- queue-runner -->$' "$STUB/comments/3" 2>/dev/null || echo 0)"
check "pr+message: comment links the PR" "yes" "$(contains "$(comments_of 3)" "https://github.com/o/r/pull/77")"
check "pr+message: comment holds the message" "yes" "$(contains "$(comments_of 3)" "no token for o/r")"
check "pr+message: comment names needs-human" "yes" "$(contains "$(comments_of 3)" "needs-human")"
check "pr+message: comment carries the totals" "yes" "$(contains "$(comments_of 3)" "$TOK_LINE")"
check "pr+message: logged as pr with its PR" \
    $'3\tpr\thttps://github.com/o/r/pull/77\t42\t94872\t1470008\t14878\t3\tsess-1' "$(log_rows)"
check "pr+message: review column says error" "error" "$(review_rows | cut -f1)"
run claim
check "pr+message: not claimed again" "" "$OUT"

reset_stub
issue 3 2026-01-01 agent-ready agent-wip
run release 3 pr https://github.com/o/r/pull/77 "$T/no-such-file.md"
check "pr+missing message file: exit 2" "2" "$RC"
check "pr+missing message file: labels untouched" "agent-ready agent-wip" "$(labels_of 3)"
check "pr+missing message file: no gh call" "no" "$([[ -e "$STUB/calls" ]] && echo yes || echo no)"
run release 3 pr https://github.com/o/r/pull/77 "$NOTE" extra
check "pr with two extra arguments: exit 2" "2" "$RC"
run release 3 pr https://github.com/o/r/pull/77
check "pr without a message: no needs-human" "no" "$(has 3 needs-human)"

reset_stub
# A human puts agent-ready back (PR closed unmerged) but leaves agent-pr.
issue 3 2026-01-01 agent-ready agent-pr
issue 4 2026-01-02 agent-ready "$P"
run claim
check "agent-pr is a skip label: claims the next issue" "4" "$OUT"
check "agent-pr is a skip label: #3 untouched" "agent-pr agent-ready" "$(labels_of 3)"

echo "== 8. release escalated =="
reset_stub
issue 3 2026-01-01 agent-ready agent-wip needs-human
run --tokens "$TOK" release 3 escalated
check "escalated: exit 0" "0" "$RC"
check "escalated: agent-wip dropped, needs-human kept" "agent-ready needs-human" "$(labels_of 3)"
check "escalated: one queue-runner comment" "1" "$(grep -c '^<!-- queue-runner -->$' "$STUB/comments/3" 2>/dev/null || echo 0)"
check "escalated: comment carries the totals" "yes" "$(contains "$(comments_of 3)" "$TOK_LINE")"
check "escalated: one row, empty PR column" \
    $'3\tescalated\t\t42\t94872\t1470008\t14878\t3\tsess-1' "$(log_rows)"
run claim
check "escalated: not claimed again" "" "$OUT"

reset_stub
issue 3 2026-01-01 agent-ready agent-wip
run release 3 escalated
check "escalated without needs-human: exit 0" "0" "$RC"
check "escalated without needs-human: needs-human added" "agent-ready needs-human" "$(labels_of 3)"
check "escalated without needs-human: warns" "yes" "$(contains "$ERR" "needs-human")"
check "escalated without --tokens: comment says tokens: unknown" "yes" "$(contains "$(comments_of 3)" "tokens: unknown")"

echo "== 9. release failed: first failure =="
reset_stub
issue 3 2026-01-01 agent-ready agent-wip "$P"
run release 3 failed "$MSG"
check "first failure: exit 0" "0" "$RC"
check "first failure: agent-failed added, agent-wip dropped" "agent-failed agent-ready $P" "$(labels_of 3)"
check "first failure: no needs-human" "no" "$(has 3 needs-human)"
check "first failure: comment holds the error" "yes" "$(contains "$(comments_of 3)" "CI red on test-foo.sh")"
check "first failure: comment holds what was tried" "yes" "$(contains "$(comments_of 3)" "Tried: two fixes")"
check "first failure without --tokens: tokens: unknown" "yes" "$(contains "$(comments_of 3)" "tokens: unknown")"
check "first failure: one row" $'3\tfailed\t\tunknown\tunknown\tunknown\tunknown\tunknown\tsess-1' "$(log_rows)"
run claim
check "first failure: the next iteration claims it again" "3" "$OUT"

echo "== 10. release failed: second failure =="
run --tokens "$TOK" release 3 failed "$MSG"
check "second failure: exit 0" "0" "$RC"
check "failed with --tokens: comment carries the totals" "yes" "$(contains "$(tail -n +4 "$STUB/comments/3")" "$TOK_LINE")"
check "failed: two releases, two rows under one header" "3" "$(log_lines)"
check "second failure: agent-failed and needs-human, no agent-wip" "agent-failed agent-ready needs-human $P" "$(labels_of 3)"
check "second failure: two error comments" "2" "$(grep -c '^----$' "$STUB/comments/3")"
run claim
check "second failure: no later iteration claims it" "" "$OUT"

echo "== 11. release: gh fails =="
reset_stub
issue 3 2026-01-01 agent-ready agent-wip
touch "$STUB/fail-edit"
run release 3 pr https://github.com/o/r/pull/77
check "release, edit fails: exit 1" "1" "$RC"
check "release, edit fails: no log row" "no" "$([[ -e "$QUEUE_RUNS_LOG" ]] && echo yes || echo no)"
reset_stub
issue 3 2026-01-01 agent-ready agent-wip
touch "$STUB/fail-view"
run release 3 failed "$MSG"
check "release failed, view fails: exit 1" "1" "$RC"
check "release failed, view fails: claim kept" "yes" "$(has 3 agent-wip)"

echo "== 11b. session column =="
reset_stub
issue 3 2026-01-01 agent-ready agent-wip
OUT=$(env -u CLAUDE_CODE_SESSION_ID bash "$QC" --repo "$R" release 3 escalated 2>/dev/null); RC=$?
check "no session id: release still exits 0" "0" "$RC"
check "no session id: empty session column" $'3\tescalated\t\tunknown\tunknown\tunknown\tunknown\tunknown\t' "$(log_rows)"

reset_stub
# A log written before #251: nine columns, no session.
printf 'date\tissue\toutcome\tpr_url\tinput_tokens\tcache_creation_input_tokens\tcache_read_input_tokens\toutput_tokens\tagents\n2026-01-01T00:00:00Z\t1\tpr\thttps://github.com/o/r/pull/1\t1\t2\t3\t4\t1\n' > "$QUEUE_RUNS_LOG"
issue 3 2026-01-01 agent-ready agent-wip
run release 3 escalated
check "old log: release exits 0" "0" "$RC"
check "old log: old row untouched" $'2026-01-01T00:00:00Z\t1\tpr\thttps://github.com/o/r/pull/1\t1\t2\t3\t4\t1' "$(sed -n 2p "$QUEUE_RUNS_LOG")"
check "old log: new row carries the session" "sess-1" "$(tail -1 "$QUEUE_RUNS_LOG" | cut -f10)"
check "old log: header gains the session and review columns" "$TSV_HEADER" "$(head -1 "$QUEUE_RUNS_LOG")"

echo "== 11c. review and fix columns (#297) =="
REVTOK="$T/review-tokens.json"
cat > "$REVTOK" <<'EOF'
{"agent_id": "r1", "totals": {"input_tokens": 10, "cache_creation_input_tokens": 20, "cache_read_input_tokens": 30, "output_tokens": 40}, "agents": 2, "models": ["claude-opus-5-5"], "summary": "review summary"}
EOF
FIXTOK="$T/fix-tokens.json"
cat > "$FIXTOK" <<'EOF'
{"agent_id": "f1", "totals": {"input_tokens": 5, "cache_creation_input_tokens": 6, "cache_read_input_tokens": 7, "output_tokens": 8}, "agents": 1, "models": ["claude-opus-5-5"], "summary": "fix summary"}
EOF

reset_stub
issue 3 2026-01-01 agent-ready agent-wip
run release 3 pr https://github.com/o/r/pull/77
check "no review options: header has the review columns" "$TSV_HEADER" "$(head -1 "$QUEUE_RUNS_LOG")"
check "no review options: header and row have the same field count" \
    "$(head -1 "$QUEUE_RUNS_LOG" | awk -F'\t' '{print NF}')" "$(tail -1 "$QUEUE_RUNS_LOG" | awk -F'\t' '{print NF}')"
check "no review options: review columns empty" "$NO_REVIEW" "$(review_rows)"

reset_stub
issue 3 2026-01-01 agent-ready agent-wip
run --tokens "$TOK" --review BLOCKING --review-final APPROVE --review-findings 4 \
    --review-tokens "$REVTOK" --fix-tokens "$FIXTOK" release 3 pr https://github.com/o/r/pull/77
check "all review options: exit 0" "0" "$RC"
check "all review options: base columns unchanged" \
    $'3\tpr\thttps://github.com/o/r/pull/77\t42\t94872\t1470008\t14878\t3\tsess-1' "$(log_rows)"
check "all review options: review columns filled" \
    $'BLOCKING\tAPPROVE\t4\t10\t20\t30\t40\t2\t5\t6\t7\t8\t1' "$(review_rows)"
check "all review options: comment keeps the whole-issue token line" "yes" "$(contains "$(comments_of 3)" "$TOK_LINE")"
check "review summary not in the comment" "no" "$(contains "$(comments_of 3)" "review summary")"

reset_stub
issue 3 2026-01-01 agent-ready agent-wip
run --review=APPROVE --review-findings=0 --review-tokens="$REVTOK" release 3 pr https://github.com/o/r/pull/77
check "--opt=value forms, no fix round: exit 0" "0" "$RC"
check "no fix round: review_final and fix columns empty" \
    $'APPROVE\t\t0\t10\t20\t30\t40\t2\t\t\t\t\t' "$(review_rows)"

reset_stub
issue 3 2026-01-01 agent-ready agent-wip
run --review error release 3 pr https://github.com/o/r/pull/77
check "verdict error: exit 0" "0" "$RC"
check "verdict error: logged" "error" "$(tail -1 "$QUEUE_RUNS_LOG" | cut -f11)"
run --review HUMAN release 3 escalated
check "verdict HUMAN: logged" "HUMAN" "$(tail -1 "$QUEUE_RUNS_LOG" | cut -f11)"

reset_stub
issue 3 2026-01-01 agent-ready agent-wip
run --review BLOCKING --review-final BLOCKING --review-findings 2 \
    --review-tokens "$T/nope.json" --fix-tokens "$FIXTOK" release 3 pr https://github.com/o/r/pull/77
check "missing review tokens file: release still exits 0" "0" "$RC"
check "missing review tokens file: warns" "yes" "$(contains "$ERR" "review tokens unknown")"
check "missing review tokens file: labels still updated" "agent-pr" "$(labels_of 3)"
check "missing review tokens file: only the review_ token columns empty" \
    $'BLOCKING\tBLOCKING\t2\t\t\t\t\t\t5\t6\t7\t8\t1' "$(review_rows)"

reset_stub
issue 3 2026-01-01 agent-ready agent-wip
printf '{"totals": ' > "$T/bad-fix.json"
run --review BLOCKING --review-final HUMAN --review-findings 1 \
    --review-tokens "$REVTOK" --fix-tokens "$T/bad-fix.json" release 3 escalated
check "malformed fix tokens file: release still exits 0" "0" "$RC"
check "malformed fix tokens file: warns" "yes" "$(contains "$ERR" "fix tokens unknown")"
check "malformed fix tokens file: only the fix_ columns empty" \
    $'BLOCKING\tHUMAN\t1\t10\t20\t30\t40\t2\t\t\t\t\t' "$(review_rows)"

reset_stub
# A log written with the #251 header: ten columns, session last.
chmod_log_mode=600
printf '%s\n2026-01-01T00:00:00Z\t1\tpr\thttps://github.com/o/r/pull/1\t1\t2\t3\t4\t1\tsess-old\n' "$TSV_HEADER_V2" > "$QUEUE_RUNS_LOG"
chmod "$chmod_log_mode" "$QUEUE_RUNS_LOG"
issue 3 2026-01-01 agent-ready agent-wip
run --review APPROVE --review-findings 0 release 3 pr https://github.com/o/r/pull/77
check "#251 log: release exits 0" "0" "$RC"
check "#251 log: header gains the review columns" "$TSV_HEADER" "$(head -1 "$QUEUE_RUNS_LOG")"
check "#251 log: header line only once" "1" "$(grep -c "^date" "$QUEUE_RUNS_LOG")"
check "#251 log: old row untouched (ten fields)" \
    $'2026-01-01T00:00:00Z\t1\tpr\thttps://github.com/o/r/pull/1\t1\t2\t3\t4\t1\tsess-old' "$(sed -n 2p "$QUEUE_RUNS_LOG")"
check "#251 log: file mode kept" "$chmod_log_mode" "$(stat -c %a "$QUEUE_RUNS_LOG")"
check "#251 log: new row carries the verdict" "APPROVE" "$(tail -1 "$QUEUE_RUNS_LOG" | cut -f11)"
check "#251 log: three lines" "3" "$(log_lines)"

reset_stub
# An unknown header is left alone; the row is still appended.
printf 'something\telse\n' > "$QUEUE_RUNS_LOG"
issue 3 2026-01-01 agent-ready agent-wip
run release 3 escalated
check "unknown header: left alone" $'something\telse' "$(head -1 "$QUEUE_RUNS_LOG")"

echo "== 11d. claim --rework (#300) =="
reset_stub
issue 1 2026-01-01 agent-rework agent-pr agent-wip
issue 2 2026-01-02 agent-rework agent-pr needs-human
issue 3 2026-01-03 agent-rework epic
issue 4 2025-12-01 agent-ready
issue 5 2026-01-05 agent-rework agent-pr
issue 6 2026-01-04 agent-rework agent-pr agent-failed
issue 8 2026-01-08 agent-rework agent-pr
run claim --rework
check "rework: exit 0" "0" "$RC"
check "rework: oldest claimable agent-rework issue (agent-failed is a retry)" "6" "$OUT"
check "rework: claimed with agent-wip" "agent-failed agent-pr agent-rework agent-wip" "$(labels_of 6)"
check "rework: agent-wip issue keeps its single claim" "agent-pr agent-rework agent-wip" "$(labels_of 1)"
check "rework: needs-human issue not claimed" "no" "$(has 2 agent-wip)"
check "rework: epic not claimed" "no" "$(has 3 agent-wip)"
check "rework: an older agent-ready issue is not taken" "no" "$(has 4 agent-wip)"
check "rework: newer rework issue untouched" "no" "$(has 5 agent-wip)"
check "rework: listed the agent-rework label" "yes" "$(contains "$(cat "$STUB/calls")" "--label agent-rework")"
run claim --rework
check "rework: next call takes the next one" "5" "$OUT"

reset_stub
issue 4 2026-01-01 agent-ready
run claim --rework
check "rework, none waiting: prints nothing" "" "$OUT"
check "rework, none waiting: exit 0" "0" "$RC"
check "rework, none waiting: agent-ready issue untouched" "agent-ready" "$(labels_of 4)"

reset_stub
issue 1 2026-01-01 agent-rework agent-pr
issue 2 2026-01-02 agent-rework agent-pr priority:low
issue 3 2026-01-03 agent-rework agent-pr priority:high
run claim --rework
check "rework, priority: high first" "3" "$OUT"
run claim --rework
check "rework, priority: then low" "2" "$OUT"
run claim --rework
check "rework, no priority: still claimed, after the prioritized ones" "1" "$OUT"
check "rework, no priority: no needs-triage" "no" "$(has 1 needs-triage)"

reset_stub
issue 3 2026-01-01 agent-rework agent-pr
issue 4 2026-01-02 agent-rework agent-pr
hook after-list "echo agent-wip >> \"\$STUB/issues/3/labels\""
run claim --rework
check "rework, race before: claims the next issue" "4" "$OUT"

reset_stub
issue 3 2026-01-01 agent-rework agent-pr
issue 4 2026-01-02 agent-rework agent-pr
hook after-claim-3 "echo needs-human >> \"\$STUB/issues/3/labels\""
run claim --rework
check "rework, race after: claims the next issue" "4" "$OUT"
check "rework, race after: #3 released again" "no" "$(has 3 agent-wip)"

reset_stub
issue 3 2026-01-01 agent-rework agent-pr
hook after-claim-3 "grep -vxF agent-rework \"\$STUB/issues/3/labels\" > \"\$STUB/l\"; mv \"\$STUB/l\" \"\$STUB/issues/3/labels\""
run claim --rework
check "rework, label removed while claiming: nothing claimed" "" "$OUT"
check "rework, label removed while claiming: no claim left" "no" "$(has 3 agent-wip)"

echo "== 11e. plain claim never takes agent-rework =="
reset_stub
issue 1 2026-01-01 agent-ready agent-rework
issue 2 2026-01-02 agent-rework agent-pr
issue 3 2026-01-03 agent-ready "$P"
run claim
check "plain claim skips an agent-rework issue" "3" "$OUT"
check "plain claim: agent-rework issue untouched" "no" "$(has 1 agent-wip)"
reset_stub
issue 2 2026-01-02 agent-rework agent-pr
run claim
check "plain claim with only rework waiting: prints nothing" "" "$OUT"

echo "== 11f. release rework =="
reset_stub
issue 3 2026-01-01 agent-pr agent-rework agent-wip
run --tokens "$TOK" --review-final APPROVE --fix-tokens "$FIXTOK" --review-tokens "$REVTOK" \
    release 3 rework https://github.com/o/r/pull/77
check "rework: exit 0" "0" "$RC"
check "rework: agent-rework and agent-wip swapped for agent-pr" "agent-pr" "$(labels_of 3)"
check "rework: one queue-runner comment" "1" "$(grep -c '^<!-- queue-runner -->$' "$STUB/comments/3" 2>/dev/null || echo 0)"
check "rework: comment links the PR" "yes" "$(contains "$(comments_of 3)" "https://github.com/o/r/pull/77")"
check "rework: comment carries the totals" "yes" "$(contains "$(comments_of 3)" "$TOK_LINE")"
check "rework: comment has no needs-human" "no" "$(contains "$(comments_of 3)" "needs-human")"
check "rework: row has outcome rework and its PR" \
    $'3\trework\thttps://github.com/o/r/pull/77\t42\t94872\t1470008\t14878\t3\tsess-1' "$(log_rows)"
check "rework: review columns filled" \
    $'\tAPPROVE\t\t10\t20\t30\t40\t2\t5\t6\t7\t8\t1' "$(review_rows)"
run claim --rework
check "rework released: not claimed again" "" "$OUT"
run claim
check "rework released: plain claim does not take it either" "" "$OUT"
# A readable list of its own, so the gate stops on the budget alone.
echo "# Escalation list" > "$T/escalation-list.md"
check "rework release counts in queue-budget.sh gate" "budget 1/2" \
    "$(QUEUE_ESCALATION_LIST="$T/escalation-list.md" bash "$SCRIPT_DIR/../queue-budget.sh" gate 2 2>/dev/null)"
check "rework release uses up a budget of 1" "stop: budget used up (1/1)" \
    "$(QUEUE_ESCALATION_LIST="$T/escalation-list.md" bash "$SCRIPT_DIR/../queue-budget.sh" gate 1 2>/dev/null)"

reset_stub
issue 3 2026-01-01 agent-rework agent-wip
run release 3 rework https://github.com/o/r/pull/77
check "rework without agent-pr on the issue: agent-pr added" "agent-pr" "$(labels_of 3)"

reset_stub
issue 3 2026-01-01 agent-pr agent-rework agent-wip
NOTE="$T/rework-note.md"
printf 'Re-review stayed BLOCKING: https://github.com/o/r/pull/77#pullrequestreview-9\n' > "$NOTE"
run --review-final BLOCKING release 3 rework https://github.com/o/r/pull/77 "$NOTE"
check "rework+note: exit 0" "0" "$RC"
check "rework+note: agent-pr and needs-human, no agent-rework" "agent-pr needs-human" "$(labels_of 3)"
check "rework+note: comment holds the note" "yes" "$(contains "$(comments_of 3)" "pullrequestreview-9")"
check "rework+note: comment names needs-human" "yes" "$(contains "$(comments_of 3)" "needs-human")"
check "rework+note: outcome rework" "rework" "$(tail -1 "$QUEUE_RUNS_LOG" | cut -f3)"
run claim --rework
check "rework+note: not claimed again" "" "$OUT"

echo "== 11g. failed and escalated rework keep agent-rework =="
reset_stub
issue 3 2026-01-01 agent-pr agent-rework agent-wip
run release 3 failed "$MSG"
check "rework failed once: agent-rework kept, agent-failed added" "agent-failed agent-pr agent-rework" "$(labels_of 3)"
check "rework failed once: logged as failed" "failed" "$(tail -1 "$QUEUE_RUNS_LOG" | cut -f3)"
run claim --rework
check "rework failed once: claimed again for its retry" "3" "$OUT"
run release 3 failed "$MSG"
check "rework failed twice: agent-rework kept, needs-human added" \
    "agent-failed agent-pr agent-rework needs-human" "$(labels_of 3)"
run claim --rework
check "rework failed twice: not claimed again" "" "$OUT"

reset_stub
issue 3 2026-01-01 agent-pr agent-rework agent-wip
run release 3 escalated
check "rework escalated: agent-rework kept, needs-human added" "agent-pr agent-rework needs-human" "$(labels_of 3)"
check "rework escalated: logged as escalated" "escalated" "$(tail -1 "$QUEUE_RUNS_LOG" | cut -f3)"
run claim --rework
check "rework escalated: not claimed until the human removes needs-human" "" "$OUT"
grep -vxF needs-human "$STUB/issues/3/labels" > "$T/l"; mv "$T/l" "$STUB/issues/3/labels"
run claim --rework
check "rework escalated, needs-human removed (D3 route): claimed again" "3" "$OUT"

echo "== 11h. rework handed back on the PR (#377) =="
# The decision card of queue-decision-card.py: two questions, A/B and A/B/C.
CARD=$'<!-- queue-runner -->\n<!-- queue-runner:decisions -->\n## Queue runner: decision card\n\n<!-- queue-runner:decisions-data {"version": 1, "answer": "choices", "questions": [{"n": 1, "options": ["A", "B"], "recommendation": "A"}, {"n": 2, "options": ["A", "B", "C"], "recommendation": null}]} -->'
GO_CARD=$'<!-- queue-runner -->\n<!-- queue-runner:decisions -->\n## Queue runner: decision card\n\n<!-- queue-runner:decisions-data {"version": 1, "answer": "go", "questions": []} -->'
REPLY_URL="https://github.com/o/r/pull/42#issuecomment-101"
# waiting_fixture: #17 waits on the human for PR #42, whose card was created on
# 01-01 and last edited on 01-02.
waiting_fixture() {
    reset_stub
    issue 17 2026-01-01 agent-pr needs-human
    pr 42 17 needs-human
    pr_comment 42 100 2026-01-01T10:00:00Z 2026-01-02T10:00:00Z User "$CARD"
}

waiting_fixture
echo agent-authored >> "$STUB/prs/42/labels"
pr_comment 42 101 2026-01-03T10:00:00Z 2026-01-03T10:00:00Z User "1A 2C"
run claim --rework
check "reply after the card: exit 0" "0" "$RC"
check "reply after the card: the issue is claimed" "17" "$OUT"
check "reply after the card: needs-human off the issue, agent-rework on, claimed" \
    "agent-pr agent-rework agent-wip" "$(labels_of 17)"
check "reply after the card: needs-human off the PR, state working (#470)" "agent-authored queue:working" "$(pr_labels 42)"
check "reply after the card: stderr names the PR and the reply" "yes yes" \
    "$(contains "$ERR" "PR #42") $(contains "$ERR" "$REPLY_URL")"
check "reply in the answer format: no warning" "no" "$(contains "$ERR" "warning")"
run claim --rework
check "reply after the card, next claim: nothing (needs-human is gone)" "" "$OUT"
check "reply after the card, next claim: labels unchanged" "agent-pr agent-rework agent-wip" "$(labels_of 17)"

waiting_fixture
pr_comment 42 101 2026-01-03T10:00:00Z 2026-01-03T10:00:00Z User "please do whatever you think best"
run claim --rework
check "free-text reply: still a go signal" "17" "$OUT"
check "free-text reply: warns that it is not in the answer format" "yes" "$(contains "$ERR" "warning")"

waiting_fixture
pr_comment 42 101 2026-01-03T10:00:00Z 2026-01-03T10:00:00Z User "1A 3B"
run claim --rework
check "reply naming an unknown question: claimed" "17" "$OUT"
check "reply naming an unknown question: the warning names it" "yes" "$(contains "$ERR" "no question 3")"

waiting_fixture
printf '[]' > "$STUB/prs/42/comments.json"
pr_comment 42 100 2026-01-01T10:00:00Z 2026-01-01T10:00:00Z User "$GO_CARD"
pr_comment 42 101 2026-01-03T10:00:00Z 2026-01-03T10:00:00Z User "go"
run claim --rework
check "go on a go card: claimed without a warning" "17 no" "$OUT $(contains "$ERR" "warning")"

waiting_fixture
pr_comment 42 101 2026-01-03T10:00:00Z 2026-01-03T10:00:00Z User $'<!-- queue-runner -->\n## Queue runner: rework round'
run claim --rework
check "marker comment after the card: nothing claimed" "" "$OUT"
check "marker comment after the card: issue untouched" "agent-pr needs-human" "$(labels_of 17)"
check "marker comment after the card: PR untouched" "needs-human" "$(pr_labels 42)"

waiting_fixture
pr_comment 42 101 2026-01-03T10:00:00Z 2026-01-03T10:00:00Z Bot "Coverage report: 91%"
run claim --rework
check "bot comment after the card: nothing claimed" "" "$OUT"

waiting_fixture
pr_comment 42 101 2026-01-02T09:00:00Z 2026-01-02T09:00:00Z User "1A 2C"
run claim --rework
check "reply before the card's last edit: nothing claimed" "" "$OUT"
check "reply before the card's last edit: issue untouched" "agent-pr needs-human" "$(labels_of 17)"

waiting_fixture
pr_comment 42 101 2026-01-03T10:00:00Z 2026-01-03T10:00:00Z User "1A 2C"
# A later loop comment on the issue (a failed rework) answered the reply already.
issue_api_comment 17 900 2026-01-04T10:00:00Z 2026-01-04T10:00:00Z User $'<!-- queue-runner -->\n## Queue runner: second failure, needs a human'
run claim --rework
check "reply before the loop's last issue comment: nothing claimed" "" "$OUT"
check "reply before the loop's last issue comment: needs-human kept" "agent-pr needs-human" "$(labels_of 17)"

reset_stub
issue 17 2026-01-01 agent-pr
pr 42 17
pr_comment 42 100 2026-01-01T10:00:00Z 2026-01-02T10:00:00Z User "$CARD"
pr_comment 42 101 2026-01-03T10:00:00Z 2026-01-03T10:00:00Z User "LGTM, merging"
run claim --rework
check "reply while nothing waits on the human (no needs-human): nothing claimed" "" "$OUT"
check "reply while nothing waits: issue untouched" "agent-pr" "$(labels_of 17)"

reset_stub
issue 17 2026-01-01 agent-pr needs-human
pr 42 17 needs-human
pr_comment 42 101 2026-01-03T10:00:00Z 2026-01-03T10:00:00Z User "1A"
run claim --rework
check "reply on a PR without a decision card: nothing claimed" "" "$OUT"

echo "== 11i. agent-rework on the PR (#377) =="
reset_stub
issue 17 2026-01-01 agent-pr
pr 42 17 agent-authored agent-rework
run claim --rework
check "PR label: the closing issue is claimed" "17" "$OUT"
check "PR label: moved to the issue" "agent-pr agent-rework agent-wip" "$(labels_of 17)"
check "PR label: removed from the PR, state working (#470)" "agent-authored queue:working" "$(pr_labels 42)"
check "PR label: stderr names the PR" "yes" "$(contains "$ERR" "PR #42")"
run claim --rework
check "PR label: not claimed twice" "" "$OUT"

reset_stub
issue 17 2026-01-01 agent-pr needs-human agent-failed
issue 18 2026-01-02 agent-pr needs-human
pr 42 17,18 agent-authored agent-rework needs-human
run claim --rework
check "PR label, two closing issues: the older is claimed" "17" "$OUT"
check "PR label, two closing issues: needs-human off #17" "agent-failed agent-pr agent-rework agent-wip" "$(labels_of 17)"
check "PR label, two closing issues: #18 moved too" "agent-pr agent-rework" "$(labels_of 18)"
check "PR label: needs-human and agent-rework off the PR, state working" "agent-authored queue:working" "$(pr_labels 42)"

reset_stub
issue 17 2026-01-01 agent-pr agent-wip
pr 42 17 agent-rework
run claim --rework
check "PR label, issue claimed by a running round: nothing claimed" "" "$OUT"
check "PR label, issue claimed: PR label kept for later" "agent-rework" "$(pr_labels 42)"
check "PR label, issue claimed: issue untouched" "agent-pr agent-wip" "$(labels_of 17)"

reset_stub
issue 17 2026-01-01 agent-ready
pr 42 17 agent-rework
run claim --rework
check "PR label on a PR whose issue is no agent PR: nothing claimed" "" "$OUT"
check "PR label on a non-agent PR: issue untouched" "agent-ready" "$(labels_of 17)"

reset_stub
issue 17 2026-01-01 agent-pr epic
pr 42 17 agent-rework
run claim --rework
check "PR label on an epic's PR: nothing claimed" "" "$OUT"

echo "== 11j. hand-back: retry and failures (#377) =="
reset_stub
issue 17 2026-01-01 agent-pr needs-human
pr 42 17 agent-authored agent-rework needs-human
touch "$STUB/fail-pr-edit"
run claim --rework
check "PR edit fails: exit 0, the claim goes on" "0" "$RC"
check "PR edit fails: its half-moved issue is not claimed" "" "$OUT"
check "PR edit fails: stderr warns and names the PR" "yes" "$(contains "$ERR" "skipped the rework handed back on PR #42")"
check "PR edit fails: PR keeps its labels" "agent-authored agent-rework needs-human" "$(pr_labels 42)"
rm -f "$STUB/fail-pr-edit"
run claim --rework
check "retry after a failed PR edit: claimed" "17" "$OUT"
check "retry after a failed PR edit: issue labels moved once" "agent-pr agent-rework agent-wip" "$(labels_of 17)"
check "retry after a failed PR edit: PR cleared, state working" "agent-authored queue:working" "$(pr_labels 42)"

reset_stub
issue 17 2026-01-01 agent-pr needs-human
pr 42 17 agent-rework needs-human
issue 18 2026-01-02 agent-pr
pr 43 18 agent-authored agent-rework
issue 19 2026-01-03 agent-pr agent-rework
touch "$STUB/fail-pr-edit-42"
run claim --rework
check "one hand-back fails: exit 0" "0" "$RC"
check "one hand-back fails: the other hand-back is claimed first" "18" "$OUT"
check "one hand-back fails: the other PR is cleared, state working" "agent-authored queue:working" "$(pr_labels 43)"
check "one hand-back fails: the failed PR keeps its labels" "agent-rework needs-human" "$(pr_labels 42)"
run claim --rework
check "one hand-back fails: an issue-side rework is still claimed" "19" "$OUT"
check "one hand-back fails: the half-moved issue is never claimed" "no" "$(has 17 agent-wip)"
rm -f "$STUB/fail-pr-edit-42"

reset_stub
issue 17 2026-01-01 agent-pr needs-human
pr 42 17 agent-rework
touch "$STUB/fail-edit"
run claim --rework
check "issue edit fails: exit 0, nothing claimed" "0 " "$RC $OUT"
check "issue edit fails: stderr names the issue" "yes" "$(contains "$ERR" "move the rework onto #17")"
check "issue edit fails: PR keeps its label" "agent-rework" "$(pr_labels 42)"
rm -f "$STUB/fail-edit"

reset_stub
issue 17 2026-01-01 agent-pr
pr 42 17 agent-rework
touch "$STUB/fail-api"
run claim --rework
check "hand-back scan fails: exit 1" "1" "$RC"
check "hand-back scan fails: nothing claimed" "" "$OUT"
check "hand-back scan fails: stderr says so" "yes" "$(contains "$ERR" "handed back")"
check "hand-back scan fails: PR untouched" "agent-rework" "$(pr_labels 42)"

reset_stub
issue 17 2026-01-01 agent-pr agent-rework
pr 42 17
run claim --rework
check "issue-side agent-rework with an open PR: still claimed" "17" "$OUT"

reset_stub
issue 17 2026-01-01 agent-pr
pr 42 17 agent-rework
run claim
check "plain claim never reads the PRs" "no" "$(contains "$(cat "$STUB/calls")" "pr list")"
check "plain claim leaves the PR label" "agent-rework" "$(pr_labels 42)"

echo "== 11k. PR state: pr-state (#470) =="
reset_stub
pr 42 17
run pr-state 42 working
check "pr-state working: exit 0" "0" "$RC"
check "pr-state working: the PR is a draft" "yes" "$(pr_draft 42)"
check "pr-state working: queue:working is its only state label" "queue:working" "$(pr_labels 42)"
check "pr-state: missing state labels created" "${STATE_LABELS[*]}" "$(repo_labels)"

pr 42 17 needs-human queue:working
draft_pr 42
rm -f "$STUB/calls"
run pr-state https://github.com/o/r/pull/42 ready
check "pr-state ready by URL: exit 0" "0" "$RC"
check "pr-state ready: ready for review" "no" "$(pr_draft 42)"
check "pr-state ready: queue:working swapped for queue:ready, other labels kept" \
    "needs-human queue:ready" "$(pr_labels 42)"
check "pr-state, labels present: none created again" "0" "$(grep -c 'label create' "$STUB/calls")"

run pr-state 42 needs-decision
check "pr-state needs-decision: only queue:needs-decision" "needs-human queue:needs-decision" "$(pr_labels 42)"
check "pr-state needs-decision: ready for review" "no" "$(pr_draft 42)"
run pr-state 42 working
check "pr-state back to working: draft with queue:working only" "yes needs-human queue:working" \
    "$(pr_draft 42) $(pr_labels 42)"

reset_stub
pr 42 17
touch "$STUB/fail-pr-ready"
run pr-state 42 working
check "draft conversion fails: exit 0" "0" "$RC"
check "draft conversion fails: warns" "yes" "$(contains "$ERR" "warning: could not convert PR #42 to a draft")"
check "draft conversion fails: the label still says working" "queue:working" "$(pr_labels 42)"

reset_stub
pr 42 17
touch "$STUB/fail-pr-edit-42"
run pr-state 42 ready
check "label edit fails: exit 1" "1" "$RC"
check "label edit fails: stderr names the PR" "yes" "$(contains "$ERR" "PR #42")"

reset_stub
pr 42 17
touch "$STUB/fail-label-create"
run pr-state 42 ready
check "label create fails: exit 1" "1" "$RC"
check "label create fails: PR untouched" "" "$(pr_labels 42)"

reset_stub
pr 42 17
touch "$STUB/race-label-create"
run pr-state 42 ready
check "label created by a concurrent run: exit 0" "0" "$RC"
check "label created by a concurrent run: state set" "no queue:ready" "$(pr_draft 42) $(pr_labels 42)"

reset_stub
pr 42 17
run pr-state https://github.com/x/other/pull/42 ready
check "pr-state, URL of another repository: not resolved against --repo" "1" "$RC"
check "pr-state, URL of another repository: this repo's #42 untouched" "" "$(pr_labels 42)"

reset_stub
pr 42 17
run pr-state 42 merged
check "pr-state with an unknown state: exit 2" "2" "$RC"
run pr-state 42
check "pr-state without a state: exit 2" "2" "$RC"
run pr-state 42 ready extra
check "pr-state with an extra argument: exit 2" "2" "$RC"
run --tokens "$TOK" pr-state 42 ready
check "pr-state with a release option: exit 2" "2" "$RC"
check "pr-state usage errors: no gh call" "no" "$([[ -e "$STUB/calls" ]] && echo yes || echo no)"

echo "== 11l. PR state at release and rework claim (#470) =="
for outcome in pr rework; do
    reset_stub
    issue 3 2026-01-01 agent-ready agent-rework agent-wip
    pr 77 3 queue:working
    draft_pr 77
    run release 3 "$outcome" https://github.com/o/r/pull/77
    check "$outcome without a note: exit 0" "0" "$RC"
    check "$outcome without a note: ready for review with queue:ready only" "no queue:ready" \
        "$(pr_draft 77) $(pr_labels 77)"

    reset_stub
    issue 3 2026-01-01 agent-ready agent-rework agent-wip
    pr 77 3 queue:working
    draft_pr 77
    run release 3 "$outcome" https://github.com/o/r/pull/77 "$MSG"
    check "$outcome with a note: exit 0" "0" "$RC"
    check "$outcome with a note: ready for review with queue:needs-decision only" "no queue:needs-decision" \
        "$(pr_draft 77) $(pr_labels 77)"
done

reset_stub
issue 3 2026-01-01 agent-ready agent-wip
touch "$STUB/fail-pr-edit-77"
run release 3 pr https://github.com/o/r/pull/77
check "release pr, PR state fails: exit 1" "1" "$RC"
check "release pr, PR state fails: claim kept" "agent-ready agent-wip" "$(labels_of 3)"
check "release pr, PR state fails: no comment" "" "$(comments_of 3)"

for outcome in escalated failed; do
    reset_stub
    issue 3 2026-01-01 agent-pr agent-rework agent-wip
    pr 42 3 queue:working
    draft_pr 42
    pr 43 3 queue:ready
    pr 44 9 queue:working
    draft_pr 44
    pr 45 x/y#3 queue:working
    draft_pr 45
    pr 46 "" queue:working
    rm "$STUB/prs/46/closes"
    if [[ "$outcome" == failed ]]; then run release 3 failed "$MSG"; else run release 3 escalated; fi
    check "$outcome: exit 0" "0" "$RC"
    check "$outcome: the working PR closing the issue gets queue:needs-decision, ready for review" \
        "no queue:needs-decision" "$(pr_draft 42) $(pr_labels 42)"
    check "$outcome: a PR closing the issue in another state is left alone" "queue:ready" "$(pr_labels 43)"
    check "$outcome: another issue's working PR is left alone" "yes queue:working" "$(pr_draft 44) $(pr_labels 44)"
    check "$outcome: a PR closing another repository's #3 is left alone" "yes queue:working" \
        "$(pr_draft 45) $(pr_labels 45)"
    check "$outcome: a PR without closing references is left alone" "queue:working" "$(pr_labels 46)"
done

reset_stub
issue 3 2026-01-01 agent-ready agent-wip
run release 3 escalated
check "escalated without a PR: no label call" "0" "$(grep -c '|label ' "$STUB/calls")"

reset_stub
issue 3 2026-01-01 agent-ready agent-wip
pr 42 3 queue:working
touch "$STUB/fail-pr-list"
run release 3 escalated
check "escalated, PR list fails: exit 1" "1" "$RC"
check "escalated, PR list fails: claim kept" "yes" "$(has 3 agent-wip)"

reset_stub
issue 17 2026-01-01 agent-pr agent-rework
pr 42 17 agent-authored queue:ready
pr 43 9 agent-authored queue:ready
run claim --rework
check "rework claim: claimed" "17" "$OUT"
check "rework claim: its PR back to draft with queue:working only" "yes agent-authored queue:working" \
    "$(pr_draft 42) $(pr_labels 42)"
check "rework claim: another issue's PR left alone" "no agent-authored queue:ready" \
    "$(pr_draft 43) $(pr_labels 43)"

reset_stub
issue 17 2026-01-01 agent-pr agent-rework
pr 42 17 queue:ready
run claim --rework
check "rework claim, the only PR lacks agent-authored: still drafted" "yes queue:working" \
    "$(pr_draft 42) $(pr_labels 42)"

reset_stub
issue 17 2026-01-01 agent-pr agent-rework
pr 42 17 agent-authored queue:ready
pr 44 17
run claim --rework
check "rework claim, two PRs close the issue: claimed (R1 escalates)" "17" "$OUT"
check "rework claim, two PRs: neither is touched" "no agent-authored queue:ready|no " \
    "$(pr_draft 42) $(pr_labels 42)|$(pr_draft 44) $(pr_labels 44)"

# A PR closing several issues (#470 1A): one issue's release does not end the
# state while another of its issues still has its round to come.
for pending in agent-rework agent-wip; do
    reset_stub
    issue 17 2026-01-01 agent-pr agent-rework agent-wip
    issue 18 2026-01-02 agent-pr "$pending"
    pr 42 17,18 queue:working
    draft_pr 42
    run release 17 rework https://github.com/o/r/pull/42
    check "shared PR, #18 has $pending: exit 0" "0" "$RC"
    check "shared PR, #18 has $pending: stays a draft with queue:working" "yes queue:working" \
        "$(pr_draft 42) $(pr_labels 42)"
    check "shared PR, #18 has $pending: says why" "yes" "$(contains "$ERR" "#18")"
done

reset_stub
issue 17 2026-01-01 agent-pr agent-rework agent-wip
issue 18 2026-01-02 agent-pr agent-rework
echo CLOSED > "$STUB/issues/18/state"
pr 42 17,18 queue:working
draft_pr 42
run release 17 rework https://github.com/o/r/pull/42
check "shared PR, the other issue closed: queue:ready" "no queue:ready" "$(pr_draft 42) $(pr_labels 42)"

reset_stub
issue 17 2026-01-01 agent-pr agent-rework agent-wip
issue 18 2026-01-02 agent-pr needs-human
pr 42 17,18 queue:working
draft_pr 42
run release 17 rework https://github.com/o/r/pull/42
check "shared PR, the other issue waits on a human: queue:needs-decision" "no queue:needs-decision" \
    "$(pr_draft 42) $(pr_labels 42)"

reset_stub
issue 17 2026-01-01 agent-pr agent-rework agent-wip
pr 42 17,x/y#18 queue:working
draft_pr 42
run release 17 rework https://github.com/o/r/pull/42
check "shared PR, another repository's #18 is not read: queue:ready" "no queue:ready" \
    "$(pr_draft 42) $(pr_labels 42)"

reset_stub
issue 17 2026-01-01 agent-pr agent-rework agent-wip
pr 42 17 queue:working
draft_pr 42
touch "$STUB/fail-pr-view"
run release 17 rework https://github.com/o/r/pull/42
check "release, PR view fails: exit 1" "1" "$RC"
check "release, PR view fails: claim kept, PR still working" "yes yes queue:working" \
    "$(has 17 agent-wip) $(pr_draft 42) $(pr_labels 42)"

reset_stub
issue 17 2026-01-01 agent-pr agent-rework agent-wip
pr 42 17 queue:working
draft_pr 42
touch "$STUB/fail-pr-ready"
run release 17 rework https://github.com/o/r/pull/42
check "release, ready for review fails: exit 1" "1" "$RC"
check "release, ready for review fails: stderr says it stays a draft" "yes" "$(contains "$ERR" "stays a draft")"
check "release, ready for review fails: claim kept" "yes" "$(has 17 agent-wip)"

for closed in CLOSED MERGED; do
    reset_stub
    issue 17 2026-01-01 agent-pr agent-rework agent-wip
    pr 42 17 queue:working
    draft_pr 42
    echo "$closed" > "$STUB/prs/42/state"
    run release 17 rework https://github.com/o/r/pull/42
    check "release, PR $closed meanwhile: exit 0" "0" "$RC"
    check "release, PR $closed meanwhile: warns" "yes" "$(contains "$ERR" "no longer open")"
    check "release, PR $closed meanwhile: label set, claim released" "queue:ready no" \
        "$(pr_labels 42) $(has 17 agent-wip)"
done

# The other closing issue waits on a human, not on a rework claim (#470).
for skip in needs-human epic; do
    reset_stub
    issue 17 2026-01-01 agent-pr agent-rework agent-wip
    issue 18 2026-01-02 agent-pr agent-rework "$skip"
    pr 42 17,18 queue:working
    draft_pr 42
    run release 17 rework https://github.com/o/r/pull/42
    want="queue:ready"; [[ "$skip" == needs-human ]] && want="queue:needs-decision"
    check "shared PR, #18 has agent-rework and $skip: not kept working" "no $want" \
        "$(pr_draft 42) $(pr_labels 42)"
done

# escalated/failed apply the same check for other closing issues (#470 1A).
for outcome in escalated failed; do
    reset_stub
    issue 17 2026-01-01 agent-pr agent-rework agent-wip needs-human
    issue 18 2026-01-02 agent-pr agent-rework
    pr 42 17,18 queue:working
    draft_pr 42
    if [[ "$outcome" == failed ]]; then run release 17 failed "$MSG"; else run release 17 escalated; fi
    check "shared PR, $outcome while #18 has its round to come: exit 0" "0" "$RC"
    check "shared PR, $outcome while #18 has its round to come: stays a draft with queue:working" \
        "yes queue:working" "$(pr_draft 42) $(pr_labels 42)"
done

reset_stub
issue 17 2026-01-01 agent-pr
pr 42 17 agent-authored agent-rework queue:needs-decision
run claim --rework
check "hand-back on the PR: claimed" "17" "$OUT"
check "hand-back on the PR: draft with queue:working only" "yes agent-authored queue:working" \
    "$(pr_draft 42) $(pr_labels 42)"

reset_stub
issue 17 2026-01-01 agent-pr agent-rework
pr 42 17 agent-authored queue:ready
touch "$STUB/fail-pr-edit-42"
run claim --rework
check "rework claim, PR state fails: exit 1" "1" "$RC"
check "rework claim, PR state fails: nothing printed" "" "$OUT"
check "rework claim, PR state fails: claim dropped again" "no" "$(has 17 agent-wip)"

echo "== 11m. rework cap: one rework round per PR (#508) =="
# The round comment of rework.md R4 step 3; queue-decision-card.py counts it.
ROUND=$'<!-- queue-runner -->\n## Queue runner: rework round\n\nAddressed: https://github.com/o/r/pull/42#pullrequestreview-9'
LIMIT_TEXT="rework limit reached"
# limit_comments <P>: the PR's refusal comments, each starting with the marker.
limit_comments() {
    jq --arg t "$LIMIT_TEXT" '[.[] | select((.body | startswith("<!-- queue-runner -->\n")) and (.body | contains($t)))] | length' \
        "$STUB/prs/$1/comments.json"
}
# mutations: the gh calls since the calls log was cleared that change anything.
mutations() { grep -cE '\|(pr (edit|comment|ready)|issue (edit|comment)) ' "$STUB/calls" 2>/dev/null; }

reset_stub
issue 17 2026-01-01 agent-pr needs-human agent-rework
pr 42 17 agent-authored agent-rework needs-human queue:needs-decision
pr_comment 42 100 2026-01-01T10:00:00Z 2026-01-03T11:00:00Z User "$CARD"
pr_comment 42 101 2026-01-03T10:00:00Z 2026-01-03T10:00:00Z User "$ROUND"
run claim --rework
check "cap, PR label: exit 0, nothing claimed" "0 " "$RC $OUT"
check "cap, PR label: one refusal comment with the marker" "1" "$(limit_comments 42)"
check "cap, PR label: the comment says what the human does" "yes" \
    "$(contains "$(jq -r '.[-1].body' "$STUB/prs/42/comments.json")" "merge, close or take over by hand")"
check "cap, PR label: agent-rework off the PR, needs-human kept, needs-decision, no draft" \
    "agent-authored needs-human queue:needs-decision no" "$(pr_labels 42) $(pr_draft 42)"
check "cap, PR label: agent-rework off the issue, needs-human kept, not claimed" \
    "agent-pr needs-human" "$(labels_of 17)"
check "cap, PR label: stderr names the PR and the reason" "yes yes" \
    "$(contains "$ERR" "PR #42") $(contains "$ERR" "$LIMIT_TEXT")"
rm -f "$STUB/calls"
run claim --rework
check "cap, PR label, second claim: nothing claimed" "0 " "$RC $OUT"
check "cap, PR label, second claim: no comment, no label change" "0 1" "$(mutations) $(limit_comments 42)"
check "cap, PR label, second claim: labels as after the refusal" \
    "agent-authored needs-human queue:needs-decision|agent-pr needs-human" "$(pr_labels 42)|$(labels_of 17)"

# waiting on the human after the round: card edited after the round comment,
# then the human's reply.
reset_stub
issue 17 2026-01-01 agent-pr needs-human
pr 42 17 needs-human queue:needs-decision
pr_comment 42 100 2026-01-01T10:00:00Z 2026-01-03T11:00:00Z User "$CARD"
pr_comment 42 101 2026-01-03T10:00:00Z 2026-01-03T10:00:00Z User "$ROUND"
pr_comment 42 102 2026-01-04T10:00:00Z 2026-01-04T10:00:00Z User "1A 2C"
run claim --rework
check "cap, reply: exit 0, nothing claimed" "0 " "$RC $OUT"
check "cap, reply: one refusal comment" "1" "$(limit_comments 42)"
check "cap, reply: PR keeps needs-human, needs-decision" "needs-human queue:needs-decision" "$(pr_labels 42)"
check "cap, reply: issue untouched" "agent-pr needs-human" "$(labels_of 17)"
check "cap, reply: stderr names the PR and the reason" "yes yes" \
    "$(contains "$ERR" "PR #42") $(contains "$ERR" "$LIMIT_TEXT")"
check "cap, reply: no hand-back reported" "no" "$(contains "$ERR" "handed back on PR #42 by the reply")"
rm -f "$STUB/calls"
run claim --rework
check "cap, reply, second claim: the reply never triggers again" "0 " "$RC $OUT"
check "cap, reply, second claim: no comment, no label change" "0 1" "$(mutations) $(limit_comments 42)"

# agent-rework set by hand on the issue; a lower candidate has no PR.
reset_stub
issue 17 2026-01-01 agent-pr agent-rework priority:high
issue 19 2026-01-03 agent-pr agent-rework priority:low
pr 42 17 agent-authored queue:ready
pr_comment 42 101 2026-01-03T10:00:00Z 2026-01-03T10:00:00Z User "$ROUND"
run claim --rework
check "cap, issue side: the lower candidate is claimed" "0 19" "$RC $OUT"
check "cap, issue side: the capped issue is not claimed, agent-rework off, needs-human on (#515 D3)" \
    "agent-pr needs-human priority:high" "$(labels_of 17)"
check "cap, issue side: PR needs-decision, no needs-human" "agent-authored queue:needs-decision" "$(pr_labels 42)"
check "cap, issue side: one refusal comment" "1" "$(limit_comments 42)"
check "cap, issue side: stderr names the PR" "yes" "$(contains "$ERR" "refused a rework of PR #42")"
check "cap, issue side: queue-decision-card.py waiting lists the PR" "[42]" \
    "$(python3 "$SCRIPT_DIR/../queue-decision-card.py" waiting --repo o/r --json | jq -c 'map(.pr)')"
rm -f "$STUB/calls"
run claim --rework
check "cap, issue side, second claim: nothing claimed" "0 " "$RC $OUT"
check "cap, issue side, second claim: no comment, no label change" "0 1" "$(mutations) $(limit_comments 42)"

# A PR that closes two issues with agent-rework gets one comment.
reset_stub
issue 17 2026-01-01 agent-pr agent-rework
issue 18 2026-01-02 agent-pr agent-rework
pr 42 17,18
pr_comment 42 101 2026-01-03T10:00:00Z 2026-01-03T10:00:00Z User "$ROUND"
run claim --rework
check "cap, two issues: nothing claimed" "" "$OUT"
check "cap, two issues: one comment" "1" "$(limit_comments 42)"
check "cap, two issues: agent-rework off both, needs-human on both" \
    "agent-pr needs-human|agent-pr needs-human" "$(labels_of 17)|$(labels_of 18)"

# No round comment: an escalated or failed rework posts none and keeps its retry.
reset_stub
issue 17 2026-01-01 agent-pr
pr 42 17 agent-authored agent-rework
pr_comment 42 100 2026-01-01T10:00:00Z 2026-01-02T10:00:00Z User "$CARD"
issue_api_comment 17 900 2026-01-04T10:00:00Z 2026-01-04T10:00:00Z User $'<!-- queue-runner -->\n## Queue runner: run failed'
run claim --rework
check "no round comment, PR label: claimed as before" "17" "$OUT"
check "no round comment: no refusal comment" "0" "$(limit_comments 42)"
reset_stub
issue 17 2026-01-01 agent-pr agent-rework
pr 42 17
pr_comment 42 100 2026-01-01T10:00:00Z 2026-01-02T10:00:00Z User "$CARD"
run claim --rework
check "no round comment, issue side: claimed as before" "17" "$OUT"
check "no round comment, issue side: PR working" "queue:working" "$(pr_labels 42)"

# A failed step warns, skips the PR and is retried by the next claim.
reset_stub
issue 17 2026-01-01 agent-pr agent-rework
issue 19 2026-01-03 agent-pr agent-rework
pr 42 17 agent-rework
pr_comment 42 101 2026-01-03T10:00:00Z 2026-01-03T10:00:00Z User "$ROUND"
touch "$STUB/fail-pr-comment"
run claim --rework
check "cap, comment fails: exit 0, the claim goes on" "0 19" "$RC $OUT"
check "cap, comment fails: stderr warns and names the PR" "yes" "$(contains "$ERR" "warning: skipped refusing the rework of PR #42")"
# The order (#515 D2): state, comment, then the agent-rework drops, so the
# trigger of every refusal stays until the steps before it succeeded.
check "cap, comment fails: the PR state is set, the agent-rework labels stay" \
    "0 agent-rework queue:needs-decision|agent-pr agent-rework" \
    "$(limit_comments 42) $(pr_labels 42)|$(labels_of 17)"
rm -f "$STUB/fail-pr-comment"
run claim --rework
check "cap, comment fails, retry: refused" "1 queue:needs-decision agent-pr needs-human" \
    "$(limit_comments 42) $(pr_labels 42) $(labels_of 17)"

reset_stub
issue 17 2026-01-01 agent-pr
pr 42 17 agent-rework
pr_comment 42 101 2026-01-03T10:00:00Z 2026-01-03T10:00:00Z User "$ROUND"
touch "$STUB/fail-pr-remove-agent-rework"
run claim --rework
check "cap, label drop fails: exit 0, nothing claimed, warning" "0  yes" "$RC $OUT $(contains "$ERR" "warning: skipped refusing")"
check "cap, label drop fails: the comment is posted, the label stays" "1 agent-rework queue:needs-decision" \
    "$(limit_comments 42) $(pr_labels 42)"
rm -f "$STUB/fail-pr-remove-agent-rework"
run claim --rework
check "cap, label drop fails, retry: the label trigger is found again, a second comment" \
    "2 queue:needs-decision agent-pr" "$(limit_comments 42) $(pr_labels 42) $(labels_of 17)"

# A reply trigger whose state change fails: no comment, so the reply cutoff
# stays before the reply and the next claim finds it again (#515 D2).
reset_stub
issue 17 2026-01-01 agent-pr needs-human
pr 42 17 needs-human queue:needs-decision
pr_comment 42 100 2026-01-01T10:00:00Z 2026-01-03T11:00:00Z User "$CARD"
pr_comment 42 101 2026-01-03T10:00:00Z 2026-01-03T10:00:00Z User "$ROUND"
pr_comment 42 102 2026-01-04T10:00:00Z 2026-01-04T10:00:00Z User "1A 2C"
touch "$STUB/fail-pr-edit-42"
run claim --rework
check "cap, reply, state fails: exit 0, nothing claimed, warning" "0  yes" "$RC $OUT $(contains "$ERR" "warning: skipped refusing")"
check "cap, reply, state fails: no refusal comment" "0" "$(limit_comments 42)"
rm -f "$STUB/fail-pr-edit-42"
run claim --rework
check "cap, reply, state fails, retry: the reply is found again and refused" "1 yes" \
    "$(limit_comments 42) $(contains "$ERR" "refused a rework of PR #42")"

echo "== 12. release: exit 0 and no temp file left, every outcome =="
# The comment body is a mktemp file; its EXIT trap must still find it once
# do_release's locals are gone (set -u turned that into a non-zero exit).
export TMPDIR="$T/tmpdir"
for outcome in pr rework escalated failed; do
    reset_stub
    rm -rf "$TMPDIR"; mkdir -p "$TMPDIR"
    issue 3 2026-01-01 agent-ready agent-wip
    case "$outcome" in
        pr)        run release 3 pr https://github.com/o/r/pull/77 ;;
        rework)    run release 3 rework https://github.com/o/r/pull/77 ;;
        escalated) run release 3 escalated ;;
        failed)    run release 3 failed "$MSG" ;;
    esac
    check "$outcome: exit 0" "0" "$RC"
    check "$outcome: no 'unbound variable' on stderr" "no" "$(contains "$ERR" "unbound variable")"
    check "$outcome: no temp file left" "" "$(ls -A "$TMPDIR")"
done
unset TMPDIR

echo "== 12b. log-runner: the runner session's own row (#270) =="
# log-runner takes no --repo, which run always passes.
run_lr() { OUT=$(bash "$QC" "$@" 2>"$T/stderr"); RC=$?; ERR=$(cat "$T/stderr"); }
reset_stub
run_lr --tokens "$TOK" log-runner
check "log-runner: exit 0" "0" "$RC"
check "log-runner: prints nothing" "" "$OUT"
check "log-runner: header written" "$TSV_HEADER" "$(head -1 "$QUEUE_RUNS_LOG" 2>/dev/null)"
check "log-runner: empty issue and PR, outcome runner, tokens, agents, session" \
    $'\trunner\t\t42\t94872\t1470008\t14878\t3\tsess-1' "$(log_rows)"
check "log-runner: review columns empty" "$NO_REVIEW" "$(review_rows)"
check "log-runner: row has the full field count" "23" "$(tail -1 "$QUEUE_RUNS_LOG" | awk -F'\t' '{ print NF }')"
check "log-runner: calls no gh" "no" "$([[ -e "$STUB/calls" ]] && echo yes || echo no)"

reset_stub
OUT=$(bash "$QC" log-runner 2>/dev/null); RC=$?
check "log-runner without --tokens or --repo: exit 0" "0" "$RC"
check "log-runner without --tokens: unknown tokens" \
    $'\trunner\t\tunknown\tunknown\tunknown\tunknown\tunknown\tsess-1' "$(log_rows)"

reset_stub
printf '%s\n' "$TSV_HEADER_V2" > "$QUEUE_RUNS_LOG"
run_lr --tokens "$TOK" log-runner
check "log-runner on an older log: header extended" "$TSV_HEADER" "$(head -1 "$QUEUE_RUNS_LOG")"

reset_stub
mkdir -p "$T/log-is-a-dir"
OUT=$(QUEUE_RUNS_LOG="$T/log-is-a-dir" bash "$QC" --tokens "$TOK" log-runner 2>"$T/stderr"); RC=$?
check "log-runner, log not writable: exit 1" "1" "$RC"
check "log-runner, log not writable: says so" "yes" "$(contains "$(cat "$T/stderr")" "could not append")"
rmdir "$T/log-is-a-dir"

reset_stub
run_lr log-runner extra
check "log-runner with an argument: exit 2" "2" "$RC"
run_lr --review APPROVE log-runner
check "log-runner with --review: exit 2" "2" "$RC"
run_lr --fix-tokens "$TOK" log-runner
check "log-runner with --fix-tokens: exit 2" "2" "$RC"
run_lr --tokens "$T/nope.json" log-runner
check "log-runner with a missing tokens file: exit 2" "2" "$RC"
run --tokens "$TOK" log-runner
check "log-runner with --repo: exit 2" "2" "$RC"
OUT=$(env -u CLAUDE_CODE_SESSION_ID bash "$QC" --tokens "$TOK" log-runner 2>"$T/stderr"); RC=$?
check "log-runner without a session id: exit 2" "2" "$RC"
check "log-runner without a session id: says so" "yes" "$(contains "$(cat "$T/stderr")" "CLAUDE_CODE_SESSION_ID")"
OUT=$(CLAUDE_CODE_SESSION_ID="" bash "$QC" --tokens "$TOK" log-runner 2>/dev/null); RC=$?
check "log-runner with an empty session id: exit 2" "2" "$RC"
run_lr --tokens "$TOK" claim
check "claim with --tokens: error names log-runner" "yes" "$(contains "$ERR" "also to log-runner")"
check "log-runner usage errors wrote no log row" "no" "$([[ -e "$QUEUE_RUNS_LOG" ]] && echo yes || echo no)"

echo "== 13. usage errors =="
reset_stub
issue 3 2026-01-01 agent-ready agent-wip
run
check "no command: exit 2" "2" "$RC"
run bogus
check "unknown command: exit 2" "2" "$RC"
run release
check "release without issue: exit 2" "2" "$RC"
run release abc escalated
check "release with non-numeric issue: exit 2" "2" "$RC"
run release 3
check "release without outcome: exit 2" "2" "$RC"
run release 3 merged
check "unknown outcome: exit 2" "2" "$RC"
run release 3 pr
check "pr without url: exit 2" "2" "$RC"
run release 3 failed
check "failed without message file: exit 2" "2" "$RC"
run release 3 failed "$T/nope.md"
check "failed with missing message file: exit 2" "2" "$RC"
run claim extra
check "claim with extra argument: exit 2" "2" "$RC"
run --tokens "$TOK" claim
check "--tokens with claim: exit 2" "2" "$RC"
run --tokens "$T/nope.json" release 3 escalated
check "--tokens with a missing file: exit 2" "2" "$RC"
printf '{"totals": ' > "$T/bad.json"
run --tokens "$T/bad.json" release 3 escalated
check "--tokens with malformed JSON: exit 2" "2" "$RC"
run --tokens
check "--tokens without a value: exit 2" "2" "$RC"
run --review approve release 3 escalated
check "--review with an unknown verdict: exit 2" "2" "$RC"
run --review-final MAYBE release 3 escalated
check "--review-final with an unknown verdict: exit 2" "2" "$RC"
run --review-findings two release 3 escalated
check "--review-findings not a count: exit 2" "2" "$RC"
run --review APPROVE claim
check "--review with claim: exit 2" "2" "$RC"
run --fix-tokens "$TOK" claim
check "--fix-tokens with claim: exit 2" "2" "$RC"
run --review-tokens
check "--review-tokens without a value: exit 2" "2" "$RC"
run claim --rework extra
check "claim --rework with an extra argument: exit 2" "2" "$RC"
run claim --bogus
check "claim with an unknown flag: exit 2" "2" "$RC"
run --tokens "$TOK" claim --rework
check "--tokens with claim --rework: exit 2" "2" "$RC"
run release 3 rework
check "rework without url: exit 2" "2" "$RC"
run release 3 rework https://github.com/o/r/pull/77 "$T/nope.md"
check "rework with missing message file: exit 2" "2" "$RC"
run release 3 rework https://github.com/o/r/pull/77 "$MSG" extra
check "rework with two extra arguments: exit 2" "2" "$RC"
check "usage errors posted no comment" "" "$(comments_of 3)"
check "usage errors wrote no log row" "no" "$([[ -e "$QUEUE_RUNS_LOG" ]] && echo yes || echo no)"
check "usage errors changed nothing" "agent-ready agent-wip" "$(labels_of 3)"
OUT=$(bash "$QC" --repo "$T/nowhere" claim 2>/dev/null); RC=$?
check "missing repo: exit 2" "2" "$RC"

echo
echo "Results: $PASS passed, $FAIL failed"
[[ "$FAIL" -eq 0 ]]
