#!/usr/bin/env python3
"""
Review threads of a PR for the queue runner (#378): list the open ones, and
reply on one with the queue-runner marker, resolving it when it was fixed or
moved to a follow-up issue (#379).

Usage:
  pr-review-threads.py list  --repo <owner/name> --pr <N> [--app] [--rejected | --all]
  pr-review-threads.py reply --repo <owner/name> --thread <id> [--app] fixed <sha>
  pr-review-threads.py reply --repo <owner/name> --thread <id> [--app] [--resolve] rejected <reason>
  pr-review-threads.py reply --repo <owner/name> --thread <id> [--app] wontfix <reason>
  pr-review-threads.py reply --repo <owner/name> --thread <id> [--app] left
  pr-review-threads.py reply --repo <owner/name> --thread <id> [--app] followup <#N|issue url>

  --app     run gh under the review GitHub App of the repo's owner
            (gh-app-token.sh; PR_THREADS_TOKEN_SCRIPT overrides the path),
            so the call shows as `<app-name>[bot]`; without it gh runs as the
            logged-in user
  --resolve only with rejected: resolve the thread after the reply (#430,
            D1). For a thread the review app opened: nobody else settles it,
            and the reason stays readable in the resolved thread. Never on a
            human reviewer's thread, which stays open for them. Any other
            outcome with --resolve is a usage error

list: every unresolved review thread of the PR, outdated ones included, as
one JSON list on stdout:

  [{"id": "PRRT_...", "path": "bin/x.sh", "line": 12, "original_line": 10,
    "outdated": false, "app_thread": true, "resolved": false,
    "rejected_before": false,
    "comments": [{"id": 123, "author": "login", "author_type": "Bot",
                  "url": "...#discussion_r123", "body": "..."}]}]

  --rejected (#444) adds the resolved review-app threads (app_thread true)
  whose last comment is a queue-runner `rejected:` reply, with "resolved":
  true: a finding the runner rejected and resolved (reply --resolve rejected).
  /pre-merge --post matches a re-review's findings against them, so a finding
  that still holds is answered in that thread instead of a new one.

  --all (#506) lists every review-app thread (app_thread true) of the PR,
  resolved or not, instead: the status of an earlier review for a delta
  review (/pre-merge --since). Threads with a human in them are left out.
  Each entry gets two more keys:

    "status"     "still open" when the thread is unresolved; for a resolved
                 one, the outcome of the last queue-runner reply: "fixed"
                 (fixed in <sha>), "rejected" (rejected:), "won't fix"
                 (won't fix:) or "follow-up" (followup:); "resolved" when
                 that reply names no outcome (left:, a re-review's "Still
                 applies") or there is none (resolved by hand), never an
                 outcome of an older reply (#515)
    "fixed_sha"  the <sha> of a "fixed" thread, else null

  --rejected and --all exclude each other.

  "rejected_before" (#444) is true when any comment of the thread is a
  queue-runner `rejected:` reply. On an open review-app thread it means a
  re-review reopened a rejection (or its resolve failed): the fix round never
  rejects it again. It does not depend on the wording of the re-review's
  reply, and it holds also when the reopen succeeded but that reply failed.

  "id" is what reply --thread takes. A comment's "id" is the number in a
  `#discussion_r<id>` URL, so a review comment maps to its thread. "line" is
  null on an outdated thread. "author" is the GraphQL login, which has no
  `[bot]` suffix (REST shows a GitHub App as `<app-name>[bot]`, GraphQL as
  `<app-name>`); "author_type" is its GraphQL `__typename` (`Bot` for a
  GitHub App, `User` for a person).

  "app_thread" (#430) is true when a GitHub App (the review app) opened the
  thread and no human took part in it: its first comment is by a `Bot` and
  every later one is by a `Bot` or is a queue-runner reply (starts with the
  marker below). It is the one rule for a review-app thread: only such a
  thread takes `reply --resolve rejected`; a thread a human wrote in stays
  open for them.

reply: one reply on the thread; its body always starts with the line
`<!-- queue-runner -->`, so rework (R3 of skills/queue-run/references/
rework.md) never reads it as review input. The outcome fixes the text:

  fixed <sha>        "fixed in <sha>", then the thread is resolved
  rejected <reason>  "rejected: <reason>", the thread stays open; with
                     --resolve it is resolved after the reply
  wontfix <reason>   "won't fix: <reason>", then the thread is resolved
                     (#506, #507 D1): the finding holds but is not worth
                     fixing in this PR (a MEDIUM/LOW one). Unlike rejected,
                     it never counts as rejected_before
  left               "left: see decision card", the thread stays open
  followup <#N|url>  "followup: out of scope for this PR, tracked in <#N|url>",
                     then the thread is resolved (#379): the follow-up issue
                     owns the finding now, not the PR. Only an outcome that
                     ends the PR's part resolves (fixed, wontfix, followup,
                     and rejected --resolve); left and a plain rejected wait
                     for a human, so they stay open

  Result on stdout:
    {"status": "replied", "thread": "...", "outcome": "fixed",
     "reply_url": "...", "resolved": true, "reopened": false}

pre-merge-post.py calls reply() of this module with reopen=True for such a
rejected thread: the thread is unresolved (stage "unresolve") before the
reply, so the disagreement is open again for the next round, and a failure
of either step never hides the thread from list --rejected. The CLI never
reopens, so its "reopened" is always false.

A GitHub failure prints {"status": "failed", "stage": "list|reply|resolve",
"error": "...", "reply_posted": false|true} on stdout ("reply_url" too when
the reply is on the thread but the resolve failed). The stage "unresolve"
comes only from reply() with reopen=True, never from the CLI.

Exit codes:
  0  listed, or replied (and resolved for fixed, wontfix, followup and
     rejected --resolve)
  2  usage error (unknown outcome, sha not hex, empty reason of rejected or
     wontfix, followup without an issue, --resolve on an outcome other than
     rejected, --rejected with --all, bad --repo or --pr); nothing was sent,
     stderr says why
  3  a gh or GitHub GraphQL error; see the JSON result
"""

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

BIN_DIR = Path(__file__).resolve().parent
TOKEN_SCRIPT_ENV = "PR_THREADS_TOKEN_SCRIPT"
DEFAULT_TOKEN_SCRIPT = BIN_DIR / "gh-app-token.sh"

# The marker every queue-runner comment starts with; rework.md R3 skips it.
MARKER = "<!-- queue-runner -->"
# GraphQL __typename of a GitHub App as comment author; its login has no [bot] suffix there.
AUTHOR_TYPE_BOT = "Bot"

OUTCOME_FIXED = "fixed"
OUTCOME_REJECTED = "rejected"
OUTCOME_WONTFIX = "wontfix"
OUTCOME_LEFT = "left"
OUTCOME_FOLLOWUP = "followup"
OUTCOMES = (OUTCOME_FIXED, OUTCOME_REJECTED, OUTCOME_WONTFIX, OUTCOME_LEFT, OUTCOME_FOLLOWUP)
# After these the PR no longer owns the finding, so the thread is resolved.
RESOLVING_OUTCOMES = (OUTCOME_FIXED, OUTCOME_WONTFIX, OUTCOME_FOLLOWUP)
# --resolve opts in to resolving after these (#430, D1: a rejected thread of the review app).
OPT_IN_RESOLVING_OUTCOMES = (OUTCOME_REJECTED,)
FIXED_PREFIX = "fixed in"
WONTFIX_PREFIX = "won't fix:"
LEFT_TEXT = "left: see decision card"
FOLLOWUP_PREFIX = "followup: out of scope for this PR, tracked in"

# Status of a review-app thread under list --all (#506), for a delta review.
THREAD_FIXED = "fixed"
THREAD_REJECTED = "rejected"
THREAD_WONTFIX = "won't fix"
THREAD_FOLLOWUP = "follow-up"
THREAD_STILL_OPEN = "still open"
THREAD_RESOLVED = "resolved"
# A follow-up issue: "#123" or its GitHub issue URL.
ISSUE_REF = re.compile(r"^(#\d+|https://github\.com/[^/\s]+/[^/\s]+/issues/\d+)$")

STATUS_REPLIED = "replied"
STATUS_FAILED = "failed"
STAGE_LIST = "list"
STAGE_REPLY = "reply"
STAGE_RESOLVE = "resolve"
STAGE_UNRESOLVE = "unresolve"
REJECTED_PREFIX = f"{OUTCOME_REJECTED}:"
# The reply text that ends a resolved thread -> its list --all status
# ("fixed in" is matched apart: it carries the sha).
OUTCOME_STATUSES = ((REJECTED_PREFIX, THREAD_REJECTED), (WONTFIX_PREFIX, THREAD_WONTFIX),
                    (FOLLOWUP_PREFIX, THREAD_FOLLOWUP))

EXIT_OK = 0
EXIT_USAGE = 2
EXIT_FAILED = 3

PAGE_SIZE = 100
ERROR_LINES = 5
SHA = re.compile(r"^[0-9a-f]{7,40}$")

THREADS_QUERY = """
query($owner: String!, $name: String!, $pr: Int!, $cursor: String) {
  repository(owner: $owner, name: $name) {
    pullRequest(number: $pr) {
      reviewThreads(first: %d, after: $cursor) {
        pageInfo { hasNextPage endCursor }
        nodes {
          id isResolved isOutdated path line originalLine
          comments(first: %d) {
            nodes { databaseId url body author { __typename login } }
          }
        }
      }
    }
  }
}
""" % (PAGE_SIZE, PAGE_SIZE)

REPLY_MUTATION = """
mutation($thread: ID!, $body: String!) {
  addPullRequestReviewThreadReply(input: {pullRequestReviewThreadId: $thread, body: $body}) {
    comment { url }
  }
}
"""

RESOLVE_MUTATION = """
mutation($thread: ID!) {
  resolveReviewThread(input: {threadId: $thread}) { thread { id isResolved } }
}
"""

UNRESOLVE_MUTATION = """
mutation($thread: ID!) {
  unresolveReviewThread(input: {threadId: $thread}) { thread { id isResolved } }
}
"""


class Usage(Exception):
    pass


class ThreadsFailed(Exception):
    def __init__(self, stage, error, reply_url=None):
        super().__init__(error)
        self.stage, self.error, self.reply_url = stage, error, reply_url


# --- reply text ---------------------------------------------------------------------

def marked(text):
    """The body of a queue-runner reply: the marker line, then the text."""
    return f"{MARKER}\n{text.strip()}"


def outcome_text(outcome, value=None):
    """The reply text of a fix-round outcome; raises Usage on a bad value."""
    value = (value or "").strip()
    if outcome == OUTCOME_FIXED:
        if not SHA.match(value):
            raise Usage(f"fixed needs a commit sha (7 to 40 lowercase hex), got {value!r}")
        return f"{FIXED_PREFIX} {value}"
    if outcome == OUTCOME_REJECTED:
        if not value:
            raise Usage("rejected needs a reason")
        return f"{REJECTED_PREFIX} {value}"
    if outcome == OUTCOME_WONTFIX:
        if not value:
            raise Usage("wontfix needs a reason")
        return f"{WONTFIX_PREFIX} {value}"
    if outcome == OUTCOME_LEFT:
        if value:
            raise Usage("left takes no text: the question goes on the decision card")
        return LEFT_TEXT
    if outcome == OUTCOME_FOLLOWUP:
        if not ISSUE_REF.match(value):
            raise Usage(f"followup needs the follow-up issue as #N or its issue URL, got {value!r}")
        return f"{FOLLOWUP_PREFIX} {value}"
    raise Usage(f"unknown outcome {outcome!r}; one of {', '.join(OUTCOMES)}")


# --- GraphQL ------------------------------------------------------------------------

def graphql(run, stage, query, variables):
    """Send one GraphQL request through run(stage, payload) -> stdout; returns its data."""
    try:
        answer = json.loads(run(stage, {"query": query, "variables": variables}))
    except ValueError as exc:
        raise ThreadsFailed(stage, f"unreadable GraphQL answer: {exc}")
    if not isinstance(answer, dict):
        raise ThreadsFailed(stage, "unreadable GraphQL answer: not an object")
    if answer.get("errors"):
        messages = [str(e.get("message", e)) for e in answer["errors"] if isinstance(e, dict)]
        raise ThreadsFailed(stage, " | ".join(messages) or "GraphQL error")
    return answer.get("data") or {}


def is_app_thread(comments):
    """True when a GitHub App opened the thread and only bots or queue-runner replies follow."""
    if not comments or comments[0]["author_type"] != AUTHOR_TYPE_BOT:
        return False
    return all(c["author_type"] == AUTHOR_TYPE_BOT or (c["body"] or "").startswith(MARKER)
               for c in comments[1:])


def runner_text(comment):
    """The text of a queue-runner reply after its marker, or None for any other comment."""
    body = comment["body"] or ""
    return body[len(MARKER):].strip() if body.startswith(MARKER) else None


def is_runner_rejection(comment):
    """True when the comment is a queue-runner `rejected:` reply."""
    return (runner_text(comment) or "").startswith(REJECTED_PREFIX)


def is_rejected_by_runner(comments):
    """True when the last comment is a queue-runner `rejected:` reply."""
    return bool(comments) and is_runner_rejection(comments[-1])


def thread_status(resolved, comments):
    """(status, fixed sha or None) of a thread for list --all (#506): the
    outcome of the most recent queue-runner reply; one that names none (left:,
    a re-review) gives resolved, never an older outcome (#515)."""
    if not resolved:
        return THREAD_STILL_OPEN, None
    text = next((t for t in map(runner_text, reversed(comments)) if t is not None), "")
    if text.startswith(f"{FIXED_PREFIX} "):
        return THREAD_FIXED, text[len(FIXED_PREFIX):].strip()
    for prefix, status in OUTCOME_STATUSES:
        if text.startswith(prefix):
            return status, None
    return THREAD_RESOLVED, None


def list_threads(run, repo, pr, rejected=False, all_app=False):
    """The unresolved review threads of the PR, in the list shape of --help; with
    rejected, also the resolved review-app threads the queue runner rejected
    (#444, D2); with all_app, every review-app thread instead, resolved or not,
    with its status (#506)."""
    if rejected and all_app:
        raise Usage("rejected and all exclude each other")
    owner, name = repo.split("/", 1)
    threads, cursor = [], None
    while True:
        data = graphql(run, STAGE_LIST, THREADS_QUERY,
                       {"owner": owner, "name": name, "pr": pr, "cursor": cursor})
        pull = ((data.get("repository") or {}).get("pullRequest"))
        if pull is None:
            raise ThreadsFailed(STAGE_LIST, f"no pull request #{pr} in {repo}")
        page = pull["reviewThreads"]
        for node in page["nodes"]:
            resolved = bool(node.get("isResolved"))
            comments = [{"id": c.get("databaseId"),
                         "author": (c.get("author") or {}).get("login"),
                         "author_type": (c.get("author") or {}).get("__typename"),
                         "url": c.get("url"), "body": c.get("body", "")}
                        for c in node["comments"]["nodes"]]
            app_thread = is_app_thread(comments)
            if all_app:
                if not app_thread:
                    continue
            elif resolved and not (rejected and app_thread and is_rejected_by_runner(comments)):
                continue
            entry = {
                "id": node["id"], "path": node.get("path"), "line": node.get("line"),
                "original_line": node.get("originalLine"), "outdated": bool(node.get("isOutdated")),
                "app_thread": app_thread, "resolved": resolved,
                "rejected_before": any(is_runner_rejection(c) for c in comments),
                "comments": comments,
            }
            if all_app:
                entry["status"], entry["fixed_sha"] = thread_status(resolved, comments)
            threads.append(entry)
        info = page["pageInfo"]
        if not info.get("hasNextPage"):
            return threads
        cursor = info["endCursor"]


def reply(run, thread, text, resolve=False, reopen=False):
    """Reply on a thread with the marker; resolve it after when asked, or
    unresolve it first (reopen, a rejected thread a re-review re-raises, #444).

    reopen unresolves before the reply: a failed unresolve posts nothing, so
    the thread keeps its `rejected:` reply last and list --rejected still finds
    it; a failed reply leaves it open, where list finds it too."""
    if resolve and reopen:
        raise Usage("resolve and reopen exclude each other")
    if reopen:
        graphql(run, STAGE_UNRESOLVE, UNRESOLVE_MUTATION, {"thread": thread})
    data = graphql(run, STAGE_REPLY, REPLY_MUTATION, {"thread": thread, "body": marked(text)})
    url = (((data.get("addPullRequestReviewThreadReply") or {}).get("comment")) or {}).get("url", "")
    if resolve:
        try:
            graphql(run, STAGE_RESOLVE, RESOLVE_MUTATION, {"thread": thread})
        except ThreadsFailed as exc:
            exc.reply_url = url
            raise
    return {"thread": thread, "reply_url": url, "resolved": resolve, "reopened": reopen}


# --- gh -----------------------------------------------------------------------------

def gh_runner(repo, app):
    """run(stage, payload) -> stdout of `gh api graphql`, under the app token when app."""
    def run(stage, payload):
        with tempfile.TemporaryDirectory(prefix="pr-review-threads.") as work:
            body = Path(work) / "request.json"
            body.write_text(json.dumps(payload), encoding="utf-8")
            cmd = ["gh", "api", "graphql", "--input", str(body)]
            if app:
                token_script = os.environ.get(TOKEN_SCRIPT_ENV) or str(DEFAULT_TOKEN_SCRIPT)
                cmd = [token_script, "--repo", repo, "--", *cmd]
            try:
                r = subprocess.run(cmd, capture_output=True, text=True)
            except OSError as exc:
                raise ThreadsFailed(stage, f"cannot run {cmd[0]}: {exc}")
        if r.returncode != 0:
            # gh exits non-zero on a GraphQL error and prints the answer on
            # stdout; graphql() reads the error messages from it.
            if r.stdout.strip().startswith("{"):
                return r.stdout
            lines = [l for l in r.stderr.splitlines() if l.strip()]
            raise ThreadsFailed(stage, " | ".join(lines[-ERROR_LINES:])
                                or f"exit {r.returncode}, no message")
        return r.stdout
    return run


# --- CLI ----------------------------------------------------------------------------

def repo_arg(value):
    if not re.match(r"^[^/\s]+/[^/\s]+$", value or ""):
        raise argparse.ArgumentTypeError(f"--repo must be owner/name, got {value!r}")
    return value


def pr_arg(value):
    try:
        number = int(value)
    except ValueError:
        number = 0
    if number <= 0:
        raise argparse.ArgumentTypeError(f"--pr must be a positive PR number, got {value!r}")
    return number


def main(argv=None):
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    p_list = sub.add_parser("list", help="the unresolved review threads of a PR")
    p_list.add_argument("--repo", required=True, type=repo_arg)
    p_list.add_argument("--pr", required=True, type=pr_arg)
    p_list.add_argument("--app", action="store_true")
    which = p_list.add_mutually_exclusive_group()
    which.add_argument("--rejected", action="store_true",
                       help="also the resolved review-app threads the queue runner rejected")
    which.add_argument("--all", action="store_true", dest="all_app",
                       help="every review-app thread, resolved or not, with its status")
    p_reply = sub.add_parser("reply", help="reply on a thread with the queue-runner marker")
    p_reply.add_argument("--repo", required=True, type=repo_arg)
    p_reply.add_argument("--thread", required=True)
    p_reply.add_argument("--app", action="store_true")
    p_reply.add_argument("--resolve", action="store_true",
                         help="resolve after the reply; only with rejected")
    p_reply.add_argument("outcome", choices=OUTCOMES)
    p_reply.add_argument("value", nargs="*",
                         help="the sha (fixed), the reason (rejected, wontfix) or the issue (followup)")
    args = parser.parse_args(argv)

    run = gh_runner(args.repo, args.app)
    try:
        if args.command == "list":
            print(json.dumps(list_threads(run, args.repo, args.pr, rejected=args.rejected,
                                          all_app=args.all_app), indent=2))
            return EXIT_OK
        if not args.thread.strip():
            raise Usage("--thread must not be empty")
        if args.resolve and args.outcome not in OPT_IN_RESOLVING_OUTCOMES:
            raise Usage(f"--resolve only goes with {', '.join(OPT_IN_RESOLVING_OUTCOMES)}, "
                        f"not {args.outcome}")
        text = outcome_text(args.outcome, " ".join(args.value))
        resolve = args.outcome in RESOLVING_OUTCOMES or args.resolve
        result = reply(run, args.thread, text, resolve=resolve)
    except Usage as exc:
        print(f"pr-review-threads: {exc}", file=sys.stderr)
        return EXIT_USAGE
    except ThreadsFailed as exc:
        out = {"status": STATUS_FAILED, "stage": exc.stage, "error": exc.error,
               "reply_posted": exc.reply_url is not None}
        if exc.reply_url is not None:
            out["reply_url"] = exc.reply_url
        print(json.dumps(out, indent=2))
        return EXIT_FAILED
    print(json.dumps({"status": STATUS_REPLIED, "outcome": args.outcome, **result}, indent=2))
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
