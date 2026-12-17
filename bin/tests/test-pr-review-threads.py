#!/usr/bin/env python3
"""
Standalone tests for pr-review-threads.py (review thread replies, #378).

Run directly: python3 bin/tests/test-pr-review-threads.py

Hermetic: `gh` is a stub first on PATH and the token script is a stub named
by PR_THREADS_TOKEN_SCRIPT, so nothing reaches GitHub. The gh stub records
every call (arguments, GH_TOKEN, the GraphQL request of --input) and answers
from fixtures; STUB_FAIL=list|reply|resolve makes that call fail like gh does
on an HTTP error, STUB_GQL_ERROR=reply answers with a GraphQL "errors" list.

Covers: list returns only unresolved threads (outdated included) over every
page, with each comment's author_type and the thread's app_thread (#430); each reply body starts with the queue-runner marker; the outcome texts;
resolve for fixed, followup and rejected --resolve only; --app goes through the token script; usage errors
send nothing; failures are a JSON result with exit 3; list --rejected adds the
resolved review-app threads the runner rejected, and reply(reopen=True)
unresolves a thread before the reply (#444); list --all lists every
review-app thread with its status, and reply wontfix always resolves with
a text list --all reads back as won't fix (#506).

When adding a case, check it actually constrains the script: break the rule
in pr-review-threads.py, confirm THIS test goes red, then revert.
"""

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

BIN = Path(__file__).resolve().parent.parent
SCRIPT = BIN / "pr-review-threads.py"
MARKER = "<!-- queue-runner -->"

passed = 0
failed = 0


def check(name, condition):
    global passed, failed
    if condition:
        print(f"PASS: {name}")
        passed += 1
    else:
        print(f"FAIL: {name}")
        failed += 1


tmp = tempfile.TemporaryDirectory()
TMP = Path(tmp.name)
STUB = TMP / "stub"
STUBBIN = TMP / "stubbin"
STUB.mkdir()
STUBBIN.mkdir()
APP_TOKEN = "stub-app-token"

GH_STUB = r'''#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
stub = Path(os.environ["STUB"])
args = sys.argv[1:]
req = json.loads(Path(args[args.index("--input") + 1]).read_text()) if "--input" in args else None
with (stub / "calls.jsonl").open("a") as fh:
    fh.write(json.dumps({"args": args, "gh_token": os.environ.get("GH_TOKEN"), "input": req}) + "\n")
fail = os.environ.get("STUB_FAIL", "")
gql_error = os.environ.get("STUB_GQL_ERROR", "")
if args[:2] != ["api", "graphql"] or req is None:
    print(f"gh stub: unexpected call {args}", file=sys.stderr); sys.exit(1)
q = req["query"]
if "reviewThreads" in q:
    kind = "list"
elif "unresolveReviewThread" in q:
    kind = "unresolve"
elif "resolveReviewThread" in q:
    kind = "resolve"
elif "addPullRequestReviewThreadReply" in q:
    kind = "reply"
else:
    kind = "other"
if fail == kind:
    print("gh: Something went wrong (HTTP 502)", file=sys.stderr); sys.exit(1)
if gql_error == kind:
    print(json.dumps({"data": None, "errors": [{"message": "Could not resolve to a node"}]}))
    print("gh: Could not resolve to a node", file=sys.stderr); sys.exit(1)
if kind == "list":
    pages = json.loads((stub / "pages.json").read_text())
    cursor = req["variables"].get("cursor")
    page = pages[0] if cursor is None else pages[int(cursor)]
    print(json.dumps({"data": {"repository": {"pullRequest": {"reviewThreads": page}}}}))
elif kind == "reply":
    print(json.dumps({"data": {"addPullRequestReviewThreadReply": {"comment": {
        "url": "https://github.com/owner/repo/pull/42#discussion_r777"}}}}))
elif kind == "resolve":
    print(json.dumps({"data": {"resolveReviewThread": {"thread": {"id": req["variables"]["thread"],
                                                                  "isResolved": True}}}}))
elif kind == "unresolve":
    print(json.dumps({"data": {"unresolveReviewThread": {"thread": {"id": req["variables"]["thread"],
                                                                    "isResolved": False}}}}))
else:
    print(f"gh stub: unexpected query {q}", file=sys.stderr); sys.exit(1)
'''

TOKEN_STUB = r'''#!/bin/bash
echo "$*" >> "$STUB/token.log"
while [[ $# -gt 0 && "$1" != "--" ]]; do shift; done
shift
GH_TOKEN=stub-app-token exec "$@"
'''

(STUBBIN / "gh").write_text(GH_STUB)
(STUBBIN / "gh").chmod(0o755)
TOKEN_SCRIPT = TMP / "gh-app-token-stub.sh"
TOKEN_SCRIPT.write_text(TOKEN_STUB)
TOKEN_SCRIPT.chmod(0o755)


# GraphQL shape, as GitHub answers it: a GitHub App is `__typename: Bot` with
# its login WITHOUT the `[bot]` suffix REST shows (#430, seen live on PR #428).
APP = {"__typename": "Bot", "login": "review-app"}
HUMAN = {"__typename": "User", "login": "jan"}


def comment(cid, author, body):
    return {"databaseId": cid, "author": author, "body": body,
            "url": f"https://github.com/owner/repo/pull/42#discussion_r{cid}"}


def thread(tid, resolved=False, outdated=False, line=12, comment_id=101, later=()):
    """A thread opened by the review app; `later` are (author, body) replies after it."""
    nodes = [comment(comment_id, APP, "**Correctness**: off by one")]
    nodes += [comment(comment_id * 10 + i, a, b) for i, (a, b) in enumerate(later, 1)]
    return {"id": tid, "isResolved": resolved, "isOutdated": outdated, "path": "bin/x.sh",
            "line": None if outdated else line, "originalLine": line, "comments": {"nodes": nodes}}


human_opened = thread("PRRT_human", comment_id=106)
human_opened["comments"]["nodes"][0]["author"] = HUMAN

# Two pages: the stub answers cursor "1" with the second one.
PAGES = [
    {"pageInfo": {"hasNextPage": True, "endCursor": "1"},
     "nodes": [thread("PRRT_open", comment_id=101), thread("PRRT_done", resolved=True, comment_id=102)]},
    {"pageInfo": {"hasNextPage": False, "endCursor": None},
     "nodes": [thread("PRRT_old", outdated=True, comment_id=103),
               thread("PRRT_ours", comment_id=104, later=[(HUMAN, f"{MARKER}\nleft: see decision card")]),
               thread("PRRT_mixed", comment_id=105, later=[(HUMAN, "I disagree, this does hold")]),
               human_opened,
               # A reopened rejection whose re-review reply failed (#444): open,
               # its rejected: reply still last.
               thread("PRRT_reopened", comment_id=110,
                      later=[(HUMAN, f"{MARKER}\nrejected: by design")]),
               # Resolved threads for list --rejected (#444, D2).
               thread("PRRT_rejected", resolved=True, comment_id=107,
                      later=[(HUMAN, f"{MARKER}\nrejected: by design")]),
               thread("PRRT_fixed", resolved=True, comment_id=108,
                      later=[(HUMAN, f"{MARKER}\nfixed in abc1234")]),
               thread("PRRT_rej_then_human", resolved=True, comment_id=109,
                      later=[(HUMAN, f"{MARKER}\nrejected: by design"), (HUMAN, "ok, agreed")]),
               # Resolved review-app threads for list --all (#506).
               thread("PRRT_wontfix", resolved=True, comment_id=111,
                      later=[(HUMAN, f"{MARKER}\nwon't fix: not worth it")]),
               thread("PRRT_followup", resolved=True, comment_id=112,
                      later=[(HUMAN, f"{MARKER}\nfollowup: out of scope for this PR, tracked in #9")]),
               thread("PRRT_fixed_rereview", resolved=True, comment_id=113,
                      later=[(HUMAN, f"{MARKER}\nfixed in def5678"),
                             (APP, "Still applies at this re-review: x")]),
               # A re-review answered a rejection, a later round left it, a human
               # resolved it (#515): no outcome after the rejection holds.
               thread("PRRT_rereviewed", resolved=True, comment_id=114,
                      later=[(HUMAN, f"{MARKER}\nrejected: by design"),
                             (HUMAN, f"{MARKER}\nStill applies at this re-review:\n\nx"),
                             (HUMAN, f"{MARKER}\nleft: see decision card")])]},
]
(STUB / "pages.json").write_text(json.dumps(PAGES))


def reset_stub():
    for name in ("calls.jsonl", "token.log"):
        (STUB / name).unlink(missing_ok=True)


def calls():
    path = STUB / "calls.jsonl"
    return [json.loads(l) for l in path.read_text().splitlines()] if path.exists() else []


def of_kind(kind):
    needle = {"list": "reviewThreads", "reply": "addPullRequestReviewThreadReply",
              "resolve": "resolveReviewThread", "unresolve": "unresolveReviewThread"}[kind]
    found = [c for c in calls() if needle in (c["input"] or {}).get("query", "")]
    if kind == "resolve":
        # "resolveReviewThread" is a substring of the unresolve mutation's name.
        found = [c for c in found if "unresolveReviewThread" not in c["input"]["query"]]
    return found


def run(*args, env_extra=None):
    reset_stub()
    env = {k: v for k, v in os.environ.items() if k not in ("GH_TOKEN", "GITHUB_TOKEN")}
    env.update(PATH=f"{STUBBIN}:{env['PATH']}", STUB=str(STUB), HOME=str(TMP / "home"),
               PR_THREADS_TOKEN_SCRIPT=str(TOKEN_SCRIPT))
    env.update(env_extra or {})
    r = subprocess.run([sys.executable, str(SCRIPT), *args], env=env, capture_output=True, text=True)
    try:
        out = json.loads(r.stdout)
    except ValueError:
        out = None
    return r, out


REPLY = ["reply", "--repo", "owner/repo", "--thread", "PRRT_open"]

# --- list -----------------------------------------------------------------------

print("--- list ---")
r, out = run("list", "--repo", "owner/repo", "--pr", "42")
ids = [t["id"] for t in out] if isinstance(out, list) else []
check("list: exit 0", r.returncode == 0)
check("list: only unresolved threads, outdated included, over both pages",
      ids == ["PRRT_open", "PRRT_old", "PRRT_ours", "PRRT_mixed", "PRRT_human", "PRRT_reopened"])
check("list: both pages were read (second with the first page's cursor)",
      [c["input"]["variables"].get("cursor") for c in of_kind("list")] == [None, "1"])
check("list: owner, name and PR number are the query variables",
      of_kind("list") and of_kind("list")[0]["input"]["variables"]
      | {"cursor": None} == {"owner": "owner", "name": "repo", "pr": 42, "cursor": None})
first = out[0] if ids else {}
check("list: a thread carries path, line, outdated and its comments with ids and urls",
      first.get("path") == "bin/x.sh" and first.get("line") == 12 and first.get("outdated") is False
      and first.get("comments", [{}])[0].get("id") == 101
      and first["comments"][0].get("url", "").endswith("#discussion_r101")
      and first["comments"][0].get("author") == "review-app")
check("list: a comment carries its author's GraphQL __typename as author_type",
      first.get("comments", [{}])[0].get("author_type") == "Bot")
check("list: an outdated thread has line null and outdated true",
      len(out or []) >= 2 and out[1]["line"] is None and out[1]["outdated"] is True
      and out[1]["original_line"] == 12)
app = {t["id"]: t.get("app_thread") for t in out or []}
check("list (#430): a thread the review app (Bot, login without [bot]) opened is an app_thread",
      app.get("PRRT_open") is True and app.get("PRRT_old") is True)
check("list (#430): a queue-runner reply (marker) by a user keeps it an app_thread",
      app.get("PRRT_ours") is True)
check("list (#430): a human reply without the marker makes it no app_thread",
      app.get("PRRT_mixed") is False)
check("list (#430): a thread a human opened is no app_thread", app.get("PRRT_human") is False)
check("list: every entry says it is not resolved",
      all(t.get("resolved") is False for t in out or []))
rejected_before = {t["id"]: t.get("rejected_before") for t in out or []}
check("list (#444): an open thread holding a queue-runner rejected: reply is rejected_before",
      rejected_before.get("PRRT_reopened") is True)
check("list (#444): a left or human reply, or none, is not rejected_before",
      all(rejected_before.get(t) is False for t in ("PRRT_open", "PRRT_ours", "PRRT_mixed")))
check("list: no mutation sent", of_kind("reply") == [] and of_kind("resolve") == [])
check("list without --app runs gh as the user (no token script)",
      not (STUB / "token.log").exists() and all(c["gh_token"] is None for c in calls()))

print("--- list --rejected (#444, D2) ---")
r, out = run("list", "--repo", "owner/repo", "--pr", "42", "--rejected")
ids = [t["id"] for t in out] if isinstance(out, list) else []
check("list --rejected: exit 0", r.returncode == 0)
check("list --rejected: the open threads plus the resolved review-app thread whose last reply "
      "is a queue-runner rejected:",
      ids == ["PRRT_open", "PRRT_old", "PRRT_ours", "PRRT_mixed", "PRRT_human", "PRRT_reopened",
              "PRRT_rejected"])
by_id = {t["id"]: t for t in out or []}
check("list --rejected: the rejected thread is marked resolved, the open ones not",
      by_id.get("PRRT_rejected", {}).get("resolved") is True
      and by_id.get("PRRT_open", {}).get("resolved") is False)
check("list --rejected: the rejected thread is rejected_before",
      by_id.get("PRRT_rejected", {}).get("rejected_before") is True)
check("list --rejected: a resolved thread fixed, or one a human answered after the rejection, "
      "is not listed", "PRRT_fixed" not in ids and "PRRT_rej_then_human" not in ids)

print("--- list --all (#506) ---")
r, out = run("list", "--repo", "owner/repo", "--pr", "42")
check("list without --all: no status keys", isinstance(out, list)
      and all("status" not in t and "fixed_sha" not in t for t in out))
r, out = run("list", "--repo", "owner/repo", "--pr", "42", "--all")
ids = [t["id"] for t in out] if isinstance(out, list) else []
check("list --all: exit 0", r.returncode == 0)
check("list --all: every review-app thread, resolved or not, none with a human in it",
      ids == ["PRRT_open", "PRRT_done", "PRRT_old", "PRRT_ours", "PRRT_reopened", "PRRT_rejected",
              "PRRT_fixed", "PRRT_wontfix", "PRRT_followup", "PRRT_fixed_rereview",
              "PRRT_rereviewed"])
by_id = {t["id"]: t for t in out or []}
check("list --all: each entry carries its resolved state",
      by_id.get("PRRT_done", {}).get("resolved") is True
      and by_id.get("PRRT_open", {}).get("resolved") is False)
status = {t["id"]: (t.get("status"), t.get("fixed_sha")) for t in out or []}
check("list --all: an unresolved thread is still open, a reopened rejection too",
      status.get("PRRT_open") == ("still open", None) and status.get("PRRT_old") == ("still open", None)
      and status.get("PRRT_ours") == ("still open", None)
      and status.get("PRRT_reopened") == ("still open", None))
check("list --all: fixed with its sha", status.get("PRRT_fixed") == ("fixed", "abc1234"))
check("list --all: a later review-app comment without the marker leaves the outcome",
      status.get("PRRT_fixed_rereview") == ("fixed", "def5678"))
check("list --all (#515): the last queue-runner reply decides; one without an outcome "
      "(a re-review, left:) is resolved, not an older rejected",
      status.get("PRRT_rereviewed") == ("resolved", None))
check("list --all: rejected, won't fix and follow-up",
      status.get("PRRT_rejected") == ("rejected", None)
      and status.get("PRRT_wontfix") == ("won't fix", None)
      and status.get("PRRT_followup") == ("follow-up", None))
check("list --all: a thread resolved without a queue-runner outcome is resolved",
      status.get("PRRT_done") == ("resolved", None))
check("list --all: a won't fix thread is not rejected_before",
      by_id.get("PRRT_wontfix", {}).get("rejected_before") is False)

r, out = run("list", "--repo", "owner/repo", "--pr", "42", env_extra={"STUB_FAIL": "list"})
check("list: gh error -> exit 3, status failed, stage list",
      r.returncode == 3 and out and out.get("status") == "failed" and out.get("stage") == "list"
      and "HTTP 502" in out.get("error", ""))

# --- reply: fixed ------------------------------------------------------------------

print("--- reply fixed ---")
r, out = run(*REPLY, "fixed", "abc1234")
replies, resolves = of_kind("reply"), of_kind("resolve")
body = replies[0]["input"]["variables"]["body"] if replies else ""
check("fixed: exit 0, status replied", r.returncode == 0 and out and out.get("status") == "replied")
check("fixed: the reply starts with the queue-runner marker line",
      body.startswith(MARKER + "\n"))
check("fixed: the reply says 'fixed in <sha>'", body == f"{MARKER}\nfixed in abc1234")
check("fixed: the reply goes to the named thread",
      replies and replies[0]["input"]["variables"]["thread"] == "PRRT_open")
check("fixed: the thread is resolved, after the reply",
      len(resolves) == 1 and resolves[0]["input"]["variables"]["thread"] == "PRRT_open"
      and calls().index(replies[0]) < calls().index(resolves[0]))
check("fixed: the result says resolved and carries the reply url",
      out and out.get("resolved") is True and out.get("reply_url", "").endswith("discussion_r777")
      and out.get("outcome") == "fixed")

# --- reply: rejected and left --------------------------------------------------------

print("--- reply rejected / left ---")
r, out = run(*REPLY, "rejected", "the", "loop", "never", "reaches", "it")
replies = of_kind("reply")
body = replies[0]["input"]["variables"]["body"] if replies else ""
check("rejected: exit 0, reply with the marker and the reason",
      r.returncode == 0 and body == f"{MARKER}\nrejected: the loop never reaches it")
check("rejected: the thread stays open (no resolve)", of_kind("resolve") == [])
check("rejected: the result says not resolved", out and out.get("resolved") is False)

r, out = run(*REPLY, "--resolve", "rejected", "by", "design")
replies, resolves = of_kind("reply"), of_kind("resolve")
body = replies[0]["input"]["variables"]["body"] if replies else ""
check("rejected --resolve (#430, D1): reply with the marker and the reason",
      r.returncode == 0 and body == f"{MARKER}\nrejected: by design")
check("rejected --resolve: the thread is resolved, after the reply",
      len(resolves) == 1 and resolves[0]["input"]["variables"]["thread"] == "PRRT_open"
      and calls().index(replies[0]) < calls().index(resolves[0]))
check("rejected --resolve: the result says resolved", out and out.get("resolved") is True
      and out.get("outcome") == "rejected")

r, out = run(*REPLY, "left")
replies = of_kind("reply")
body = replies[0]["input"]["variables"]["body"] if replies else ""
check("left: exit 0, reply 'left: see decision card' with the marker",
      r.returncode == 0 and body == f"{MARKER}\nleft: see decision card")
check("left: the thread stays open (no resolve)", of_kind("resolve") == [])

print("--- reply wontfix (#506, D5) ---")
r, out = run(*REPLY, "wontfix", "cosmetic,", "not", "worth", "a", "round")
replies, resolves = of_kind("reply"), of_kind("resolve")
body = replies[0]["input"]["variables"]["body"] if replies else ""
check("wontfix: exit 0, reply \"won't fix: <reason>\" with the marker",
      r.returncode == 0 and body == f"{MARKER}\nwon't fix: cosmetic, not worth a round")
check("wontfix: the thread is always resolved, after the reply",
      len(resolves) == 1 and resolves[0]["input"]["variables"]["thread"] == "PRRT_open"
      and calls().index(replies[0]) < calls().index(resolves[0]))
check("wontfix: the result says resolved", out and out.get("resolved") is True
      and out.get("outcome") == "wontfix")
# The text the reply wrote is the text list --all reads back.
saved_pages = (STUB / "pages.json").read_text()
(STUB / "pages.json").write_text(json.dumps([{
    "pageInfo": {"hasNextPage": False, "endCursor": None},
    "nodes": [thread("PRRT_open", resolved=True, comment_id=120, later=[(HUMAN, body)])]}]))
r, out = run("list", "--repo", "owner/repo", "--pr", "42", "--all")
check("wontfix: list --all reports the thread it replied on as won't fix",
      isinstance(out, list) and [(t["id"], t["status"]) for t in out] == [("PRRT_open", "won't fix")])
(STUB / "pages.json").write_text(saved_pages)

# --- reply: followup (#379) -----------------------------------------------------------

print("--- reply followup ---")
r, out = run(*REPLY, "followup", "#123")
replies, resolves = of_kind("reply"), of_kind("resolve")
body = replies[0]["input"]["variables"]["body"] if replies else ""
check("followup: exit 0, reply with the marker and the follow-up issue",
      r.returncode == 0 and body == f"{MARKER}\nfollowup: out of scope for this PR, tracked in #123")
check("followup: the thread is resolved after the reply (the issue owns the finding now)",
      len(resolves) == 1 and resolves[0]["input"]["variables"]["thread"] == "PRRT_open"
      and calls().index(replies[0]) < calls().index(resolves[0]))
check("followup: the result says resolved", out and out.get("resolved") is True
      and out.get("outcome") == "followup")
r, out = run(*REPLY, "followup", "https://github.com/owner/repo/issues/123")
check("followup: an issue URL is accepted too",
      r.returncode == 0 and of_kind("reply")
      and of_kind("reply")[0]["input"]["variables"]["body"].endswith("tracked in https://github.com/owner/repo/issues/123"))

# --- --app ----------------------------------------------------------------------------

print("--- --app ---")
r, out = run(*REPLY, "--app", "fixed", "abc1234")
token_log = (STUB / "token.log").read_text() if (STUB / "token.log").exists() else ""
check("--app: every gh call carries the app token", calls() and all(c["gh_token"] == APP_TOKEN
                                                                    for c in calls()))
check("--app: the token script is asked for the repo",
      token_log and all(l.startswith("--repo owner/repo -- gh api graphql") for l in token_log.splitlines()))

# --- usage errors send nothing ---------------------------------------------------------

print("--- usage errors ---")
for name, args in [("fixed without sha", [*REPLY, "fixed"]),
                   ("fixed with a non-hex sha", [*REPLY, "fixed", "HEAD"]),
                   ("rejected without reason", [*REPLY, "rejected"]),
                   ("left with text", [*REPLY, "left", "why"]),
                   ("unknown outcome", [*REPLY, "resolved"]),
                   ("followup without issue", [*REPLY, "followup"]),
                   ("followup with a bare number", [*REPLY, "followup", "123"]),
                   ("followup with a PR url", [*REPLY, "followup", "https://github.com/owner/repo/pull/5"]),
                   ("--resolve on fixed", [*REPLY, "--resolve", "fixed", "abc1234"]),
                   ("--resolve on left", [*REPLY, "--resolve", "left"]),
                   ("--resolve on followup", [*REPLY, "--resolve", "followup", "#123"]),
                   ("wontfix without reason", [*REPLY, "wontfix"]),
                   ("wontfix with a blank reason", [*REPLY, "wontfix", " "]),
                   ("--resolve on wontfix", [*REPLY, "--resolve", "wontfix", "why"]),
                   ("list --all with --rejected",
                    ["list", "--repo", "owner/repo", "--pr", "42", "--all", "--rejected"]),
                   ("empty thread", ["reply", "--repo", "owner/repo", "--thread", " ", "left"]),
                   ("bad --repo", ["list", "--repo", "repo", "--pr", "42"]),
                   ("bad --pr", ["list", "--repo", "owner/repo", "--pr", "0"]),
                   ("no subcommand", [])]:
    r, out = run(*args)
    check(f"{name}: exit 2, nothing sent", r.returncode == 2 and calls() == [])

# --- failures ----------------------------------------------------------------------------

print("--- failures ---")
r, out = run(*REPLY, "fixed", "abc1234", env_extra={"STUB_FAIL": "reply"})
check("reply gh error: exit 3, stage reply, reply_posted false, no resolve",
      r.returncode == 3 and out and out.get("stage") == "reply" and out.get("reply_posted") is False
      and of_kind("resolve") == [])

r, out = run(*REPLY, "fixed", "abc1234", env_extra={"STUB_GQL_ERROR": "reply"})
check("reply GraphQL error: exit 3, the GraphQL message is the error",
      r.returncode == 3 and out and out.get("stage") == "reply"
      and "Could not resolve to a node" in out.get("error", ""))

r, out = run(*REPLY, "fixed", "abc1234", env_extra={"STUB_FAIL": "resolve"})
check("resolve error after the reply: exit 3, stage resolve, reply_posted true with its url",
      r.returncode == 3 and out and out.get("stage") == "resolve" and out.get("reply_posted") is True
      and out.get("reply_url", "").endswith("discussion_r777"))

# --- reply(reopen=True), the module call of pre-merge-post.py (#444, D2) ----------------

print("--- reply reopen ---")
import importlib.util
_spec = importlib.util.spec_from_file_location("pr_review_threads", SCRIPT)
T = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(T)
sent = []


def fake_run(stage, payload):
    sent.append((stage, payload["query"]))
    if "unresolveReviewThread" in payload["query"]:
        return json.dumps({"data": {"unresolveReviewThread": {"thread": {"isResolved": False}}}})
    return json.dumps({"data": {"addPullRequestReviewThreadReply": {"comment": {"url": "u"}}}})


res = T.reply(fake_run, "PRRT_rejected", "Still applies", reopen=True)
check("reopen: the thread is unresolved first, then the reply goes out",
      [s for s, _ in sent] == [T.STAGE_UNRESOLVE, T.STAGE_REPLY]
      and "unresolveReviewThread" in sent[0][1])
check("reopen: the result says reopened and not resolved",
      res.get("reopened") is True and res.get("resolved") is False)
sent.clear()
res = T.reply(fake_run, "PRRT_open", "Still applies")
check("no reopen: only the reply", [s for s, _ in sent] == [T.STAGE_REPLY]
      and res.get("reopened") is False)


def failing_unresolve(stage, payload):
    if stage == T.STAGE_UNRESOLVE:
        return json.dumps({"errors": [{"message": "forbidden"}]})
    return fake_run(stage, payload)


sent.clear()
try:
    T.reply(failing_unresolve, "PRRT_rejected", "Still applies", reopen=True)
    check("reopen failure raises ThreadsFailed before any reply", False)
except T.ThreadsFailed as exc:
    # No reply posted: the thread keeps its rejected: reply last, so
    # list --rejected still finds it in a later round.
    check("reopen failure raises ThreadsFailed before any reply",
          exc.stage == T.STAGE_UNRESOLVE and sent == [])

# --- CLI --------------------------------------------------------------------------------

print("--- CLI ---")
r = subprocess.run([sys.executable, str(SCRIPT), "--help"], capture_output=True, text=True)
check("--help exits 0", r.returncode == 0)
check("--help documents the marker, the outcomes and the exit codes",
      MARKER in r.stdout and "fixed in <sha>" in r.stdout and "left: see decision card" in r.stdout
      and "Exit codes" in r.stdout)
check("--help documents --resolve for rejected", "--resolve" in r.stdout)
check("--help documents list --rejected", "--rejected" in r.stdout)
check("--help documents list --all, its statuses and the wontfix outcome",
      "--all" in r.stdout and "still open" in r.stdout and "won't fix: <reason>" in r.stdout
      and "wontfix <reason>" in r.stdout)

tmp.cleanup()

print(f"\nResults: {passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
