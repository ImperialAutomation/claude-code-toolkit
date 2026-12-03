#!/usr/bin/env bash
# retro-pr.sh: put /retro's project-doc changes on a retro-* branch in a
# linked worktree, then open them as a PR and remove the worktree.
#
# Why this exists
# ---------------
# A retro writes CLAUDE.md, docs/development/ and scripts/ changes in whatever
# project the session ran in. Committed on the checked-out branch they ride
# along with unrelated work, or land on the base branch unreviewed. This script
# is the one implementation of "a fresh branch from the base, in its own tree,
# opened as a PR" that /retro (and /retro auto) call, in two steps around the
# skill's own writing and committing.
#
# Inside the issue workflow a retro does not need its own PR: its commits ride
# along on the issue branch and reach review with the feature PR. route
# decides which of the two applies.
#
# Usage:
#   retro-pr.sh [--repo DIR] route [--issue N]
#   retro-pr.sh [--repo DIR] prepare <slug>
#   retro-pr.sh [--repo DIR] prepare <slug> --join <retro-branch>
#   retro-pr.sh publish <worktree> --title <title> --body-file <file>
#
# route
#   Picks the tree a retro commits its project docs in. With --issue N: the
#   worktree git-resolve-worktree.sh --issue N finds on issue-<N>-*, from any
#   tree of the repository (the live toolkit checkout stays on main, its issue
#   branch lives in a sibling). Without it: the tree at --repo, when its branch
#   is issue-<nr>-*. A base branch (origin/develop, origin/HEAD's target), a
#   protected one (protected-branches.sh: the fixed list plus the repo's own),
#   a detached HEAD or the live toolkit checkout never qualifies. Fetches
#   nothing and changes nothing.
#
# prepare
#   Fetches origin, picks the base and creates a linked worktree on a new
#   branch retro-<YYYY-MM-DD>-<slug> from origin/<base>, at the sibling
#   <main-worktree>-<branch>. With --join it uses that existing retro-* branch
#   (local or on origin) instead: a worktree already on it is reused when
#   clean, otherwise one is created; either way it is fast-forwarded to
#   origin/<branch>. A branch checked out in the main worktree or the caller's
#   own tree, or one that has diverged from origin, is refused before any tree
#   is created. The caller's own tree is never checked out or changed.
#
#   Base: origin/develop when it exists, otherwise the target of origin/HEAD.
#   The checked-out branch never decides, so a session on main in a repo with
#   develop still gets develop.
#
# publish
#   Refuses a worktree with uncommitted changes or no new commits: none ahead
#   of origin/<branch> when the branch has an open PR, otherwise none ahead of
#   origin/<base> (so a publish whose push went through but whose PR did not
#   can be run again). Pushes the branch and opens a PR (reusing an open one)
#   through git-push-pr-merge.sh --no-merge, so nothing is merged. Then
#   removes the worktree. The branch stays, locally and on origin. The PR goes
#   to the base of the branch's open PR when it has one, otherwise to <base>.
#
# Output (stdout):
#   route    ROUTE: issue-branch, then WORKTREE: <path>, BRANCH: <branch> and
#            ISSUE: <nr>, one per line; or ROUTE: pr alone, with the reason on
#            stderr
#   prepare  WORKTREE: <path>, BRANCH: <branch>, BASE: <base>, one per line
#   publish  git-push-pr-merge.sh's PR_EDIT: (only on a changed reused PR),
#            PR_NUMBER:, PR_URL: and STATUS: lines, then REMOVED: <worktree>.
#            Its progress output goes to stderr.
#
# Exit codes:
#   0 = done (route: either answer)
#   1 = refused: no repository, two worktrees on issue-<N>-*, no base (no
#       origin/develop and no origin/HEAD), branch already exists, branch to
#       join not found, worktree
#       dirty or path taken, nothing to publish, or a git/gh step failed
#   2 = usage error

set -uo pipefail

BIN_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
# shellcheck source=bin/lib/live-checkout.sh
. "$BIN_DIR/lib/live-checkout.sh"
# shellcheck source=bin/lib/git-env.sh
. "$BIN_DIR/lib/git-env.sh"
# shellcheck source=bin/lib/protected-branches.sh
. "$BIN_DIR/lib/protected-branches.sh"

USAGE="usage: retro-pr.sh [--repo DIR] route [--issue N]
       retro-pr.sh [--repo DIR] prepare <slug> [--join <retro-branch>]
       retro-pr.sh publish <worktree> --title <title> --body-file <file>"
usage() { echo "$USAGE" >&2; exit 2; }
die() { echo "retro-pr.sh: $*" >&2; exit 1; }

# Every retro branch carries this prefix; the parallel-branch check in /retro
# lists branches by it.
BRANCH_PREFIX="retro-"
DEVELOP="develop"
# The issue branch convention: issue-<nr>-<slug>.
ISSUE_BRANCH_RE='^issue-([0-9]+)-'
# The lines of git-push-pr-merge.sh's output that publish passes on to stdout.
PUSH_RESULT_LINES='^(PR_EDIT|PR_NUMBER|PR_URL|STATUS): '

# An exported GIT_DIR or GIT_WORK_TREE would point every git call below at
# another repository. Nothing here needs them.
git_env_isolate || die "cannot clear the git environment"

REPO="."
while [[ $# -gt 0 ]]; do
    case "$1" in
        --repo) [[ $# -ge 2 ]] || usage; REPO="$2"; shift 2 ;;
        -h|--help) awk 'NR == 1 { next } /^#/ { sub(/^# ?/, ""); print; next } { exit }' "$0"; exit 0 ;;
        -*) usage ;;
        *) break ;;
    esac
done
[[ $# -ge 1 ]] || usage
COMMAND="$1"; shift

has_ref() { # dir ref
    git -C "$1" rev-parse --verify -q "$2" >/dev/null
}

# Print the base branch of the repository at <dir>, or fail when it has none.
retro_base() { # dir
    if has_ref "$1" "refs/remotes/origin/$DEVELOP"; then
        echo "$DEVELOP"
        return 0
    fi
    origin_head_branch "$1"
}

# Fetch origin and print the base branch of the repository at <dir>. A failed
# fetch (offline, sandbox) still leaves the last fetched refs. Meant for $(...),
# where die ends only the subshell: the caller adds `|| exit 1`.
fetch_base() { # dir
    git -C "$1" fetch -q origin >&2 \
        || echo "retro-pr.sh: fetching origin failed; using the last fetched refs." >&2
    retro_base "$1" \
        || die "no base: origin/$DEVELOP does not exist and origin/HEAD is not set (git remote set-head origin --auto)"
}

is_dirty() { # worktree
    [[ -n "$(git -C "$1" status --porcelain 2>/dev/null)" ]]
}

# Succeed unless the local <branch> and origin/<branch> have diverged. A local
# branch ahead of origin (an earlier publish that failed) is fine.
can_fast_forward() { # dir branch
    has_ref "$1" "refs/heads/$2" && has_ref "$1" "refs/remotes/origin/$2" || return 0
    git -C "$1" merge-base --is-ancestor "refs/heads/$2" "refs/remotes/origin/$2" \
        || git -C "$1" merge-base --is-ancestor "refs/remotes/origin/$2" "refs/heads/$2"
}

# Bring a joined worktree up to the branch's state on origin, so a commit made
# there pushes as a fast-forward instead of being rejected.
fast_forward() { # worktree branch
    has_ref "$1" "refs/remotes/origin/$2" || return 0
    git -C "$1" merge -q --ff-only "origin/$2" >&2 \
        || die "$2 in $1 has diverged from origin/$2; reconcile it by hand"
}

prepare() {
    local slug="" join="" root main base branch path existing
    while [[ $# -gt 0 ]]; do
        case "$1" in
            --join) [[ $# -ge 2 ]] || usage; join="$2"; shift 2 ;;
            -*) usage ;;
            *) [[ -z "$slug" ]] || usage; slug="$1"; shift ;;
        esac
    done
    [[ -n "$slug" ]] || usage
    # The slug becomes part of a branch name and a path: keep it kebab-case.
    if [[ ! "$slug" =~ ^[a-z0-9][a-z0-9-]*$ ]]; then
        echo "retro-pr.sh: slug '$slug' is not kebab-case" >&2
        usage
    fi
    if [[ -n "$join" && "$join" != "$BRANCH_PREFIX"* ]]; then
        echo "retro-pr.sh: --join takes a ${BRANCH_PREFIX}* branch, not '$join'" >&2
        usage
    fi

    root=$(git -C "$REPO" rev-parse --show-toplevel 2>/dev/null) || die "$REPO is not inside a git repository"
    main=$(main_worktree_root "$root")
    git -C "$root" remote get-url origin >/dev/null 2>&1 || die "$root has no origin remote; no base to branch from"

    base=$(fetch_base "$root") || exit 1

    if [[ -n "$join" ]]; then
        branch="$join"
        # Checked before any tree exists, so a refusal leaves nothing behind.
        can_fast_forward "$root" "$branch" \
            || die "$branch has diverged from origin/$branch; reconcile it by hand"
        existing=$(awk -F'\t' -v b="$branch" '$2 == b { print $1; exit }' <<< "$(worktree_list "$root")")
        if [[ -n "$existing" ]]; then
            # The main worktree or the caller's own tree is the session's
            # checkout: writing there is what this script exists to avoid, and
            # publish would refuse it or remove the session's tree.
            [[ "$existing" != "$main" && "$existing" != "$root" ]] \
                || die "$branch is checked out in $existing, the session's own tree; switch that tree to another branch first"
            # A registration whose directory is gone (prunable) would otherwise
            # pass as clean and be handed out as a tree that does not exist.
            [[ -d "$existing" ]] || die "$branch is registered at $existing, which no longer exists; run git worktree prune first"
            is_dirty "$existing" && die "$existing (on $branch) has uncommitted changes; commit or discard them there first"
            path="$existing"
        else
            path="$main-$branch"
            [[ -e "$path" ]] && die "$path exists but is not a worktree on $branch"
            if has_ref "$root" "refs/heads/$branch"; then
                git -C "$root" worktree add -q "$path" "$branch" >&2 || die "could not create $path"
            elif has_ref "$root" "refs/remotes/origin/$branch"; then
                git -C "$root" worktree add -q --no-track -b "$branch" "$path" "origin/$branch" >&2 \
                    || die "could not create $path"
            else
                die "branch $branch exists neither locally nor on origin"
            fi
        fi
        fast_forward "$path" "$branch"
    else
        branch="$BRANCH_PREFIX$(date +%F)-$slug"
        if has_ref "$root" "refs/heads/$branch" || has_ref "$root" "refs/remotes/origin/$branch"; then
            die "branch $branch already exists; pass --join $branch to add to it, or pick another slug"
        fi
        path="$main-$branch"
        [[ -e "$path" ]] && die "$path already exists"
        has_ref "$root" "refs/remotes/origin/$base" || die "origin/$base does not exist; cannot branch from it"
        # --no-track: an upstream of origin/<base> would point a later plain
        # push at the base branch. The push in publish sets the real upstream.
        git -C "$root" worktree add -q --no-track -b "$branch" "$path" "origin/$base" >&2 \
            || die "could not create $path"
    fi

    echo "WORKTREE: $path"
    echo "BRANCH: $branch"
    echo "BASE: $base"
}

# Answer the PR route, with why on stderr.
route_pr() { # tree reason
    echo "ROUTE: pr"
    echo "retro-pr.sh: $1 $2; project docs take the PR route" >&2
}

route() {
    local issue="" root tree branch nr base live
    while [[ $# -gt 0 ]]; do
        case "$1" in
            --issue) [[ $# -ge 2 && "$2" =~ ^[0-9]+$ ]] || usage; issue="$2"; shift 2 ;;
            *) usage ;;
        esac
    done

    root=$(git -C "$REPO" rev-parse --show-toplevel 2>/dev/null) || die "$REPO is not inside a git repository"
    tree="$root"
    if [[ -n "$issue" ]]; then
        # Without a tree on issue-<N>-* it answers the caller's own tree, which
        # the issue check below then judges. Two such trees: its stderr lists them.
        tree=$(cd "$root" && "$BIN_DIR/git-resolve-worktree.sh" --issue "$issue") || exit 1
    fi
    branch=$(git -C "$tree" branch --show-current)

    if [[ ! "$branch" =~ $ISSUE_BRANCH_RE ]]; then
        route_pr "$tree" "is on '${branch:-a detached HEAD}', not an issue-<nr>-* branch"
        return 0
    fi
    nr="${BASH_REMATCH[1]}"
    if [[ -n "$issue" && "$nr" != "$issue" ]]; then
        route_pr "$tree" "is on $branch, not on issue-$issue-*"
        return 0
    fi
    base=$(retro_base "$tree" 2>/dev/null) || base=""
    if [[ "$branch" == "$base" ]] || is_protected_branch "$tree" "$branch"; then
        route_pr "$tree" "is on $branch, a base or protected branch"
        return 0
    fi
    # Every commit there is live in every session before review.
    live=$(live_checkout_root)
    if [[ -n "$live" && "$tree" == "$live" ]]; then
        route_pr "$tree" "is the live toolkit checkout"
        return 0
    fi

    echo "ROUTE: issue-branch"
    echo "WORKTREE: $tree"
    echo "BRANCH: $branch"
    echo "ISSUE: $nr"
}

publish() {
    local wt="" title="" body="" root main branch base since pr_json pr_base ahead out status
    while [[ $# -gt 0 ]]; do
        case "$1" in
            --title) [[ $# -ge 2 ]] || usage; title="$2"; shift 2 ;;
            --body-file) [[ $# -ge 2 ]] || usage; body="$2"; shift 2 ;;
            -*) usage ;;
            *) [[ -z "$wt" ]] || usage; wt="$1"; shift ;;
        esac
    done
    [[ -n "$wt" && -n "$title" && -n "$body" ]] || usage

    root=$(git -C "$wt" rev-parse --show-toplevel 2>/dev/null) || die "$wt is not inside a git worktree"
    main=$(main_worktree_root "$root")
    # publish ends by removing the tree, so it only accepts the kind prepare made.
    [[ "$root" != "$main" ]] || die "$root is the main worktree, not a retro worktree"
    branch=$(git -C "$root" branch --show-current)
    [[ "$branch" == "$BRANCH_PREFIX"* ]] || die "$root is on '${branch:-a detached HEAD}', not a ${BRANCH_PREFIX}* branch"
    is_dirty "$root" && die "$root has uncommitted changes; commit them with git-commit.sh --repo $root first"

    base=$(fetch_base "$root") || exit 1

    # A branch on origin with an open PR (joined) already carries published
    # commits; only the ones on top of them are new. That PR keeps its own base:
    # the base rule may answer differently now (develop created since), and
    # git-push-pr-merge.sh reuses a PR only against the base it is given. A
    # branch on origin without an open PR (an earlier publish pushed, then gh
    # failed) has no PR yet, so it counts against the base like a new one.
    # Without an answer from gh the stricter origin/<branch> holds.
    since="origin/$base"
    if has_ref "$root" "refs/remotes/origin/$branch"; then
        since="origin/$branch"
        if pr_json=$(cd "$root" && gh pr list --head "$branch" --state open --json baseRefName 2>/dev/null); then
            pr_base=$(jq -r '.[0].baseRefName // empty' <<< "$pr_json" 2>/dev/null)
            if [[ -n "$pr_base" ]]; then
                base="$pr_base"
            else
                since="origin/$base"
            fi
        fi
    fi
    ahead=$(git -C "$root" rev-list --count "$since..HEAD" 2>/dev/null) || die "cannot compare $branch with $since"
    [[ "$ahead" -gt 0 ]] || die "nothing to publish: $branch has no commits ahead of $since"

    out=$("$BIN_DIR/git-push-pr-merge.sh" --repo "$root" --base "$base" --title "$title" \
        --body-file "$body" --no-merge)
    status=$?
    grep -vE "$PUSH_RESULT_LINES" <<< "$out" >&2
    grep -E "$PUSH_RESULT_LINES" <<< "$out"
    [[ "$status" -eq 0 ]] || die "push or PR failed; $root is kept"

    git -C "$main" worktree remove "$root" >&2 || die "PR opened, but removing $root failed"
    echo "REMOVED: $root"
}

case "$COMMAND" in
    route) route "$@" ;;
    prepare) prepare "$@" ;;
    publish) publish "$@" ;;
    *) usage ;;
esac
