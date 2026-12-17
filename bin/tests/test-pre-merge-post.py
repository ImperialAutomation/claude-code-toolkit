#!/usr/bin/env python3
"""
Standalone tests for pre-merge-post.py (/pre-merge --post, #296).

Run directly: python3 bin/tests/test-pre-merge-post.py

Hermetic: `gh` is a stub first on PATH and the token script is a stub named
by PRE_MERGE_TOKEN_SCRIPT, so nothing reaches GitHub and no app credentials
are read. The gh stub records every call (arguments, GH_TOKEN, the --input
body) and answers from fixtures; STUB_FAIL=files|threads|review|thread|label
makes that call fail, STUB_FAIL_THREAD=<id> only the reply on that thread,
STUB_NO_TOKEN makes the token stub fail like a missing app.
PRE_MERGE_FINDINGS_LOG points at a temp file, which posting must not write.

Covers the verdict-to-review-event mapping (APPROVE, REQUEST_CHANGES,
COMMENT), the needs-human label on the PR and every linked issue for HUMAN,
the question/options/recommendation in the review body, inline comments for
findings on a diff line (the rest in the body), one review per run, every
post failure as a distinct result that carries no verdict, a delta review
(#506) that posts the same verdict and findings as pre-merge-verdict.py on a
temp git repo, and --medium-low-in-body (MEDIUM/LOW findings only in the
body, with a permalink; no inline comment, thread reply or reopen).

When adding a case, check it actually constrains the script: break the rule
in pre-merge-post.py, confirm THIS test goes red, then revert.
"""

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

BIN = Path(__file__).resolve().parent.parent
SCRIPT_PATH = BIN / "pre-merge-post.py"
VERDICT_PATH = BIN / "pre-merge-verdict.py"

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
LOG = TMP / "pre-merge-findings.tsv"
APP_TOKEN = "stub-app-token"

GH_STUB = r'''#!/usr/bin/env python3
import json, os, re, sys
from pathlib import Path
stub = Path(os.environ["STUB"])
args = sys.argv[1:]
body = None
if "--input" in args:
    body = json.loads(Path(args[args.index("--input") + 1]).read_text())
with (stub / "calls.jsonl").open("a") as fh:
    fh.write(json.dumps({"args": args, "gh_token": os.environ.get("GH_TOKEN"), "input": body}) + "\n")
fail = os.environ.get("STUB_FAIL", "")
path = next((a for a in args if a.startswith("repos/")), "")
if args[:2] == ["api", "graphql"]:
    q = (body or {}).get("query", "")
    if "reviewThreads" in q:
        if fail == "threads":
            print("gh: Bad credentials (HTTP 401)", file=sys.stderr); sys.exit(1)
        print(json.dumps({"data": {"repository": {"pullRequest": {"reviewThreads": {
            "pageInfo": {"hasNextPage": False, "endCursor": None},
            "nodes": json.loads((stub / "threads.json").read_text())}}}}}))
    elif "unresolveReviewThread" in q:
        if fail == "unresolve":
            print("gh: Resource not accessible by integration (HTTP 403)", file=sys.stderr); sys.exit(1)
        print(json.dumps({"data": {"unresolveReviewThread": {"thread": {"isResolved": False}}}}))
    elif "addPullRequestReviewThreadReply" in q:
        thread = (body or {}).get("variables", {}).get("thread")
        if fail == "thread" or thread == os.environ.get("STUB_FAIL_THREAD"):
            print("gh: Resource not accessible by integration (HTTP 403)", file=sys.stderr); sys.exit(1)
        print(json.dumps({"data": {"addPullRequestReviewThreadReply": {"comment": {
            "url": "https://github.com/owner/repo/pull/42#discussion_r555"}}}}))
    else:
        print(f"gh stub: unexpected query {q}", file=sys.stderr); sys.exit(1)
elif re.search(r"/pulls/\d+/files", path):
    if fail == "files":
        print("gh: Not Found (HTTP 404)", file=sys.stderr); sys.exit(1)
    sys.stdout.write((stub / "files.out").read_text())
elif re.fullmatch(r"repos/[^/]+/[^/]+/pulls/\d+", path):
    if fail == "head":
        print("gh: Not Found (HTTP 404)", file=sys.stderr); sys.exit(1)
    print(json.dumps({"number": 42, "head": {"sha": "abcdef0123456789abcdef0123456789abcdef01"}}))
elif path.endswith("/reviews"):
    if fail == "review":
        print("gh: Unprocessable Entity (HTTP 422)", file=sys.stderr); sys.exit(1)
    print(json.dumps({"id": 9001, "state": "COMMENTED",
                      "html_url": "https://github.com/owner/repo/pull/42#pullrequestreview-9001"}))
elif path.endswith("/labels"):
    if fail == "label":
        print("gh: Resource not accessible by integration (HTTP 403)", file=sys.stderr); sys.exit(1)
    print(json.dumps([{"name": "needs-human"}]))
else:
    print(f"gh stub: unexpected call {args}", file=sys.stderr); sys.exit(1)
'''

TOKEN_STUB = r'''#!/bin/bash
echo "$*" >> "$STUB/token.log"
if [[ -n "${STUB_NO_TOKEN:-}" ]]; then
    echo "gh-app-token.sh: no GitHub App for owner owner: app-id is missing or unreadable" >&2
    exit 1
fi
while [[ $# -gt 0 && "$1" != "--" ]]; do shift; done
shift
GH_TOKEN=stub-app-token exec "$@"
'''

(STUBBIN / "gh").write_text(GH_STUB)
(STUBBIN / "gh").chmod(0o755)
TOKEN_SCRIPT = TMP / "gh-app-token-stub.sh"
TOKEN_SCRIPT.write_text(TOKEN_STUB)
TOKEN_SCRIPT.chmod(0o755)

# Two pages, as `gh api --paginate` prints them: concatenated arrays.
# bin/x.sh: right-side lines 1-4; a.py: lines 10-12; img.png has no patch.
PAGE1 = [{"filename": "bin/x.sh", "patch": "@@ -1,3 +1,4 @@\n line1\n+line2\n line3\n-old\n+line4"}]
PAGE2 = [{"filename": "a.py", "patch": "@@ -10,2 +10,3 @@\n ctx\n+new\n ctx2"},
         {"filename": "img.png"}]
(STUB / "files.out").write_text(json.dumps(PAGE1) + json.dumps(PAGE2) + "\n")
# Open review threads of the PR (unresolved; one outdated). PRRT_gone is not
# in the list: resolved since, or never there.
(STUB / "threads.json").write_text(json.dumps([
    {"id": "PRRT_open", "isResolved": False, "isOutdated": False, "path": "bin/x.sh",
     "line": 2, "originalLine": 2, "comments": {"nodes": []}},
    {"id": "PRRT_outdated", "isResolved": False, "isOutdated": True, "path": "a.py",
     "line": None, "originalLine": 9, "comments": {"nodes": []}},
    {"id": "PRRT_resolved", "isResolved": True, "isOutdated": False, "path": "a.py",
     "line": 11, "originalLine": 11, "comments": {"nodes": []}},
    # A review-app thread the queue runner rejected and resolved (#444, D2).
    {"id": "PRRT_rejected", "isResolved": True, "isOutdated": False, "path": "a.py",
     "line": 12, "originalLine": 12, "comments": {"nodes": [
         {"databaseId": 1, "url": "u1", "body": "**Correctness**: x",
          "author": {"__typename": "Bot", "login": "review-app"}},
         {"databaseId": 2, "url": "u2", "body": "<!-- queue-runner -->\nrejected: by design",
          "author": {"__typename": "User", "login": "jan"}}]}}]))
MARKER = "<!-- queue-runner -->"

REPORT = "## Pre-Merge Quality Gate\n\nthe Phase 9 report\n"
REPORT_FILE = TMP / "report.md"
REPORT_FILE.write_text(REPORT)

HUMAN_Q = [{"question": "Should bin/old.sh be deleted, given other repos call it?",
            "options": ["A: delete it", "B: keep a wrapper for one release"],
            "recommendation": "B, because two projects still call it"}]
HUMAN_FILE = TMP / "human.json"
HUMAN_FILE.write_text(json.dumps(HUMAN_Q))

ESC_HIT = {"category": "interface", "file": "bin/old.sh", "reason": "deleted"}


def gates(**sections):
    payload = {"repo": "owner/repo", "pr": 42, "branch": "issue-1-x"}
    payload.update(sections)
    return payload


def finding(path="bin/x.sh", line=2, shadow="MEDIUM", summary="off by one"):
    return {"file": path, "line": line, "summary": summary,
            "failure_scenario": "loop skips the last item", "shadow_severity": shadow}


def reset_stub():
    for name in ("calls.jsonl", "token.log"):
        (STUB / name).unlink(missing_ok=True)


def calls():
    path = STUB / "calls.jsonl"
    return [json.loads(l) for l in path.read_text().splitlines()] if path.exists() else []


def graphql_calls(needle):
    return [c for c in calls() if c["args"][:2] == ["api", "graphql"]
            and needle in (c["input"] or {}).get("query", "")]


def review_calls():
    return [c for c in calls() if any(a.endswith("/reviews") for a in c["args"])]


def label_calls():
    return [c for c in calls() if any(a.endswith("/labels") for a in c["args"])]


def head_calls():
    return [c for c in calls() if "repos/owner/repo/pulls/42" in c["args"]]


def run(payload, *extra, human=True, env_extra=None, raw_args=None, cwd=None):
    """Run the poster; returns (CompletedProcess, parsed stdout)."""
    reset_stub()
    gates_file = TMP / "gates.json"
    gates_file.write_text(json.dumps(payload))
    env = {k: v for k, v in os.environ.items() if k not in ("GH_TOKEN", "GITHUB_TOKEN")}
    env.update(PATH=f"{STUBBIN}:{env['PATH']}", STUB=str(STUB), HOME=str(TMP / "home"),
               PRE_MERGE_TOKEN_SCRIPT=str(TOKEN_SCRIPT), PRE_MERGE_FINDINGS_LOG=str(LOG))
    env.update(env_extra or {})
    args = raw_args if raw_args is not None else (
        ["--gates", str(gates_file), "--body", str(REPORT_FILE)]
        + (["--human", str(HUMAN_FILE)] if human else []) + list(extra))
    r = subprocess.run([sys.executable, str(SCRIPT_PATH), *args], env=env,
                       capture_output=True, text=True, cwd=cwd)
    try:
        out = json.loads(r.stdout)
    except ValueError:
        out = {}
    return r, out


# --- the mapping itself, where #295's verdict rules live --------------------

print("--- verdict -> review event mapping ---")
spec = importlib.util.spec_from_file_location("pre_merge_verdict", VERDICT_PATH)
verdict_mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(verdict_mod)
check("APPROVE -> APPROVE", verdict_mod.REVIEW_EVENTS.get("APPROVE") == "APPROVE")
check("BLOCKING -> REQUEST_CHANGES", verdict_mod.REVIEW_EVENTS.get("BLOCKING") == "REQUEST_CHANGES")
check("HUMAN -> COMMENT", verdict_mod.REVIEW_EVENTS.get("HUMAN") == "COMMENT")
check("every verdict has exactly one review event",
      set(verdict_mod.REVIEW_EVENTS) == {verdict_mod.APPROVE, verdict_mod.BLOCKING, verdict_mod.HUMAN})
check("the HUMAN label is needs-human", verdict_mod.HUMAN_LABEL == "needs-human")

# --- APPROVE ----------------------------------------------------------------

print("--- APPROVE ---")
r, out = run(gates(tests={"passed": 3, "failed": 0, "skipped": 0}), human=False)
rc = review_calls()
check("APPROVE: exit 0, status posted", r.returncode == 0 and out.get("status") == "posted")
check("APPROVE: one review with event APPROVE",
      len(rc) == 1 and rc[0]["input"]["event"] == "APPROVE")
check("APPROVE: output names verdict and event",
      out.get("verdict") == "APPROVE" and out.get("event") == "APPROVE")
check("APPROVE: no label added", label_calls() == [] and out.get("labeled") == [])
check("APPROVE: the review goes to the PR of the gates file",
      len(rc) == 1 and "repos/owner/repo/pulls/42/reviews" in rc[0]["args"])
check("every gh call carries the app token (went through the token script)",
      calls() and all(c["gh_token"] == APP_TOKEN for c in calls()))
token_log = (STUB / "token.log").read_text() if (STUB / "token.log").exists() else ""
check("the token script is asked for the repo of the gates file",
      token_log and all(l.startswith("--repo owner/repo -- gh ") for l in token_log.splitlines()))
check("the report body is in the review body",
      len(rc) == 1 and REPORT.strip() in rc[0]["input"]["body"])
check("the review URL is reported", out.get("review_url", "").endswith("pullrequestreview-9001"))
check("posting writes no findings-log row (the verdict run already did)", not LOG.exists())

# --- BLOCKING with inline comments --------------------------------------------

print("--- BLOCKING and inline comments ---")
r, out = run(gates(
    correctness_findings=[finding(line=2), finding(line=50, summary="outside the diff"),
                          finding(line=None, summary="file only")],
    review_findings=[{"severity": "HIGH", "finding": "uncaught error", "location": "a.py:11"},
                     {"severity": "MEDIUM", "finding": "magic number", "location": "a.py:3"},
                     {"severity": "LOW", "finding": "no location", "location": "-"}]),
    human=False)
rc = review_calls()
review = rc[0]["input"] if len(rc) == 1 else {}
comments = review.get("comments", [])
check("BLOCKING: exit 0, event REQUEST_CHANGES",
      r.returncode == 0 and review.get("event") == "REQUEST_CHANGES" and out.get("event") == "REQUEST_CHANGES")
check("BLOCKING: one review per run, comments in the same review", len(rc) == 1)
check("finding on a diff line -> inline comment on that path and line, right side",
      any(c.get("path") == "bin/x.sh" and c.get("line") == 2 and c.get("side") == "RIGHT"
          and "off by one" in c.get("body", "") for c in comments))
check("/review finding with file:line on the diff -> inline comment",
      any(c.get("path") == "a.py" and c.get("line") == 11 and "uncaught error" in c.get("body", "")
          for c in comments))
check("only the two diff-line findings are inline", len(comments) == 2)
body = review.get("body", "")
check("a finding on a line outside the diff goes into the body",
      "outside the diff" in body and "bin/x.sh:50" in body and "magic number" in body)
check("a correctness finding without a line goes into the body", "file only" in body)
check("output counts inline and body findings",
      out.get("inline_comments") == 2 and out.get("body_findings") == 3)
check("the PR files are read with pagination",
      any("--paginate" in c["args"]
          and any(a.startswith("repos/owner/repo/pulls/42/files") for a in c["args"]) for c in calls()))
check("BLOCKING: no label", label_calls() == [])

# --- HUMAN --------------------------------------------------------------------

print("--- HUMAN ---")
r, out = run(gates(escalation={"hits": [ESC_HIT], "linked_issues": [{"number": 7, "labels": []},
                                                                    {"number": 8, "labels": []}]},
                   correctness_findings=[finding(line=4, summary="still blocking")],
                   tests={"passed": 1, "failed": 1, "skipped": 0}))
rc = review_calls()
review = rc[0]["input"] if len(rc) == 1 else {}
body = review.get("body", "")
check("HUMAN (with BLOCKING findings too): event COMMENT",
      r.returncode == 0 and review.get("event") == "COMMENT" and out.get("verdict") == "HUMAN")
check("HUMAN: question, options and recommendation in the body",
      HUMAN_Q[0]["question"] in body and "A: delete it" in body
      and "B: keep a wrapper for one release" in body and HUMAN_Q[0]["recommendation"] in body)
check("HUMAN: the human reasons are in the body", "bin/old.sh" in body and "interface" in body)
check("HUMAN: the BLOCKING reasons stay listed in the body", "1 failed" in body)
check("HUMAN: the BLOCKING finding is still an inline comment",
      any(c.get("line") == 4 and "still blocking" in c.get("body", "") for c in review.get("comments", [])))
targets = sorted(next((a for a in c["args"] if a.endswith("/labels")), "") for c in label_calls())
check("HUMAN: needs-human on the PR and on every linked issue",
      targets == ["repos/owner/repo/issues/42/labels", "repos/owner/repo/issues/7/labels",
                  "repos/owner/repo/issues/8/labels"])
check("HUMAN: the label added is needs-human",
      label_calls() and all(c["input"] == {"labels": ["needs-human"]} for c in label_calls()))
kinds = ["review" if any(a.endswith("/reviews") for a in c["args"])
         else "label" if any(a.endswith("/labels") for a in c["args"]) else "other" for c in calls()]
check("HUMAN: the labels go on after the review",
      "label" in kinds and kinds.index("review") < kinds.index("label"))
check("HUMAN: output lists the labeled numbers", out.get("labeled") == [42, 7, 8])

r, out = run(gates(escalation={"hits": [ESC_HIT], "linked_issues": [{"number": 42, "labels": []}]}))
check("a linked issue equal to the PR number is labeled once",
      len(label_calls()) == 1 and out.get("labeled") == [42])

r, out = run(gates(escalation={"hits": [ESC_HIT]}), human=False)
check("HUMAN without --human: exit 2, nothing posted", r.returncode == 2 and calls() == [])
check("HUMAN without --human: the error names --human", "--human" in r.stderr)

for name, content in [("an empty list", []),
                      ("a question with one option",
                       [{"question": "q", "options": ["A"], "recommendation": "A"}]),
                      ("no recommendation", [{"question": "q", "options": ["A", "B"]}]),
                      ("not JSON", None)]:
    bad = TMP / "bad-human.json"
    bad.write_text("{nope" if content is None else json.dumps(content))
    r, out = run(gates(escalation={"hits": [ESC_HIT]}), raw_args=[
        "--gates", str(TMP / "gates.json"), "--body", str(REPORT_FILE), "--human", str(bad)])
    check(f"--human with {name}: exit 2, nothing posted", r.returncode == 2 and calls() == [])

# --- findings on an open review thread (#378) ---------------------------------

print("--- findings on an open thread ---")
r, out = run(gates(tests={"passed": 1, "failed": 0, "skipped": 0}), human=False)
check("no finding names a thread: the open threads are not read",
      r.returncode == 0 and graphql_calls("reviewThreads") == [] and out.get("thread_replies") == [])

r, out = run(gates(
    correctness_findings=[dict(finding(line=2, summary="off by one"), thread="PRRT_open"),
                          dict(finding(line=3, summary="gone thread"), thread="PRRT_gone"),
                          dict(finding(line=4, summary="resolved thread"), thread="PRRT_resolved")],
    review_findings=[{"severity": "MEDIUM", "finding": "outdated one", "location": "a.py:9",
                      "thread": "PRRT_outdated"}]), human=False)
rc = review_calls()
review = rc[0]["input"] if len(rc) == 1 else {}
comments = review.get("comments", [])
replies = graphql_calls("addPullRequestReviewThreadReply")
reply_vars = [c["input"]["variables"] for c in replies]
check("thread findings: exit 0, posted", r.returncode == 0 and out.get("status") == "posted")
check("the open threads are read once, under the app token",
      len(graphql_calls("reviewThreads")) == 1
      and all(c["gh_token"] == APP_TOKEN for c in graphql_calls("reviewThreads")))
check("a finding on an open thread opens no new inline comment",
      not any("off by one" in c.get("body", "") for c in comments))
check("a finding on an open thread is a reply on that thread",
      any(v["thread"] == "PRRT_open" and "off by one" in v["body"] for v in reply_vars))
check("an outdated open thread is replied on too (no line needed)",
      any(v["thread"] == "PRRT_outdated" and "outdated one" in v["body"] for v in reply_vars))
check("exactly the two open threads get a reply", sorted(v["thread"] for v in reply_vars)
      == ["PRRT_open", "PRRT_outdated"])
check("every reply starts with the queue-runner marker line",
      reply_vars and all(v["body"].startswith(MARKER + "\n") for v in reply_vars))
check("the replies go out under the app token",
      replies and all(c["gh_token"] == APP_TOKEN for c in replies))
check("a finding whose thread is no longer open is posted as a new inline comment",
      any(c.get("line") == 3 and "gone thread" in c.get("body", "") for c in comments)
      and any(c.get("line") == 4 and "resolved thread" in c.get("body", "") for c in comments))
check("the review body lists the threaded findings with their thread ids",
      "Findings on an open review thread" in review.get("body", "")
      and "PRRT_open" in review.get("body", "") and "PRRT_outdated" in review.get("body", ""))
kinds = ["review" if c in rc else "reply" if c in replies else "other" for c in calls()]
check("the replies go out after the review",
      "reply" in kinds and kinds.index("review") < kinds.index("reply"))
check("output lists the reply urls",
      out.get("thread_replies") == ["https://github.com/owner/repo/pull/42#discussion_r555"] * 2)

print("--- findings on a rejected, resolved thread (#444) ---")
r, out = run(gates(
    correctness_findings=[dict(finding(line=12, path="a.py", summary="still off"),
                               thread="PRRT_rejected"),
                          dict(finding(line=2, summary="off by one"), thread="PRRT_open")]),
    human=False)
rc = review_calls()
review = rc[0]["input"] if len(rc) == 1 else {}
reply_vars = [c["input"]["variables"] for c in graphql_calls("addPullRequestReviewThreadReply")]
unresolves = [c["input"]["variables"]["thread"] for c in graphql_calls("unresolveReviewThread")]
check("rejected thread: exit 0, posted", r.returncode == 0 and out.get("status") == "posted")
check("rejected thread: no new inline comment for its finding",
      not any("still off" in c.get("body", "") for c in review.get("comments", [])))
check("rejected thread: the finding is a reply on the rejected thread",
      any(v["thread"] == "PRRT_rejected" and "still off" in v["body"] for v in reply_vars))
check("rejected thread: it is unresolved; an open thread is not",
      unresolves == ["PRRT_rejected"])
calls_seq = [c["input"]["query"] for c in calls() if c["args"][:2] == ["api", "graphql"]]
check("rejected thread: the unresolve comes before its reply",
      [i for i, q in enumerate(calls_seq) if "unresolveReviewThread" in q][0]
      < [i for i, q in enumerate(calls_seq) if "addPullRequestReviewThreadReply" in q][0])
check("rejected thread: the review body lists it as reopened",
      "PRRT_rejected" in review.get("body", "") and "reopened" in review.get("body", ""))

r, out = run(gates(correctness_findings=[dict(finding(line=12, path="a.py"), thread="PRRT_rejected")]),
             human=False, env_extra={"STUB_FAIL": "unresolve"})
check("rejected thread: an unresolve error is exit 3, stage thread, review posted",
      r.returncode == 3 and out.get("stage") == "thread" and out.get("review_posted") is True
      and "PRRT_rejected" in out.get("error", ""))
check("rejected thread: a failed unresolve posts no reply and lists none",
      graphql_calls("addPullRequestReviewThreadReply") == [] and out.get("thread_replies") == [])

r, out = run(gates(correctness_findings=[dict(finding(line=2), thread="")]), human=False)
check("an empty thread id: exit 2, nothing posted", r.returncode == 2 and calls() == [])

r, out = run(gates(correctness_findings=[dict(finding(line=2), thread="PRRT_open")]), human=False,
             env_extra={"STUB_FAIL": "threads"})
check("open threads unreadable: exit 3, stage threads, no review posted",
      r.returncode == 3 and out.get("stage") == "threads" and review_calls() == []
      and out.get("review_posted") is False)

r, out = run(gates(correctness_findings=[dict(finding(line=2), thread="PRRT_open")]), human=False,
             env_extra={"STUB_FAIL": "thread"})
check("thread reply error after the review: exit 3, stage thread, review_posted true",
      r.returncode == 3 and out.get("stage") == "thread" and out.get("review_posted") is True
      and "PRRT_open" in out.get("error", "") and "verdict" not in out)

r, out = run(gates(
    correctness_findings=[dict(finding(line=2, summary="off by one"), thread="PRRT_open")],
    review_findings=[{"severity": "MEDIUM", "finding": "outdated one", "location": "a.py:9",
                      "thread": "PRRT_outdated"}]), human=False,
    env_extra={"STUB_FAIL_THREAD": "PRRT_open"})
replied = [c["input"]["variables"]["thread"] for c in graphql_calls("addPullRequestReviewThreadReply")]
check("one failed reply: the other thread is still replied on",
      r.returncode == 3 and replied == ["PRRT_open", "PRRT_outdated"])
check("one failed reply: the error names only the failed thread",
      "PRRT_open" in out.get("error", "") and "PRRT_outdated" not in out.get("error", ""))
check("one failed reply: thread_replies lists the reply that went out",
      out.get("thread_replies") == ["https://github.com/owner/repo/pull/42#discussion_r555"])

r, out = run(gates(escalation={"hits": [ESC_HIT], "linked_issues": [{"number": 7, "labels": []}]},
                   correctness_findings=[dict(finding(line=2), thread="PRRT_open")]),
             env_extra={"STUB_FAIL": "thread"})
check("HUMAN with a failed reply: exit 3, stage thread, yet the PR and the issue are labeled",
      r.returncode == 3 and out.get("stage") == "thread"
      and sorted(a for c in label_calls() for a in c["args"] if a.endswith("/labels")) == [
          "repos/owner/repo/issues/42/labels", "repos/owner/repo/issues/7/labels"])

# --- follow-up findings (#379) ----------------------------------------------------

print("--- follow-up findings ---")
r, out = run(gates(
    correctness_findings=[dict(finding(line=2, shadow="HIGH", summary="redirect gap"),
                               followup="bin/x.sh:redirect-gap"),
                          dict(finding(line=3, shadow="HIGH", summary="old hint"),
                               thread="PRRT_open", followup="PRRT_open")],
    review_findings=[{"severity": "MEDIUM", "finding": "magic number", "location": "a.py:11"}]),
    human=False)
rc = review_calls()
review = rc[0]["input"] if len(rc) == 1 else {}
body = review.get("body", "")
check("follow-up HIGH findings only: exit 0, event APPROVE (they do not block)",
      r.returncode == 0 and review.get("event") == "APPROVE" and out.get("verdict") == "APPROVE")
check("a follow-up finding is no inline comment",
      not any("redirect gap" in c.get("body", "") or "old hint" in c.get("body", "")
              for c in review.get("comments", [])))
check("the in-scope finding next to them is still inline",
      any("magic number" in c.get("body", "") for c in review.get("comments", [])))
check("the body lists the follow-ups with their keys under the follow-up heading",
      "Out of scope: follow-up issues" in body and "redirect gap" in body
      and "bin/x.sh:redirect-gap" in body and "old hint" in body)
check("a follow-up finding on an open thread gets no 'still applies' reply (pr-followup.py answers it)",
      graphql_calls("addPullRequestReviewThreadReply") == [] and graphql_calls("reviewThreads") == [])
check("output counts the follow-ups", out.get("followups") == 2 and out.get("body_findings") == 0)

# --- delta review (#506) ---------------------------------------------------------

print("--- delta review ---")
REPO = TMP / "delta-repo"
REPO.mkdir()


def git(*args):
    """git in the delta repo, without the user's hooks, signing or identity."""
    return subprocess.run(["git", "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false",
                           "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
                          cwd=REPO, capture_output=True, text=True, check=True).stdout.strip()


def commit(files, message):
    for name, text in files.items():
        (REPO / name).parent.mkdir(parents=True, exist_ok=True)
        (REPO / name).write_text(text)
    git("add", "-A")
    git("commit", "-q", "-m", message)
    return git("rev-parse", "HEAD")


git("init", "-q")
x_lines = [f"x{n}" for n in range(1, 11)]
a_lines = [f"a{n}" for n in range(1, 13)]
BASE = commit({"bin/x.sh": "\n".join(x_lines) + "\n", "a.py": "\n".join(a_lines) + "\n"}, "base")
x_lines[1], x_lines[2], a_lines[10] = "x2 changed", "x3 changed", "a11 changed"
HEAD = commit({"bin/x.sh": "\n".join(x_lines) + "\n", "a.py": "\n".join(a_lines) + "\n"}, "head")
# Delta lines: bin/x.sh 2 and 3, a.py 11; all of them on the stub's PR diff too.
DELTA = {"base": BASE, "head": HEAD}


def verdict_of(payload):
    """pre-merge-verdict.py on the same gates, in the delta repo."""
    gates_file = TMP / "verdict-gates.json"
    gates_file.write_text(json.dumps(payload))
    r = subprocess.run([sys.executable, str(VERDICT_PATH), "--input", str(gates_file)],
                       cwd=REPO, capture_output=True, text=True,
                       env=dict(os.environ, PRE_MERGE_FINDINGS_LOG=str(TMP / "verdict-log.tsv")))
    return json.loads(r.stdout) if r.returncode == 0 else {}


IN_DELTA = ("in delta high", "in delta medium")
OUT_DELTA = ("outside delta high", "outside review high")
delta_gates = gates(
    delta=DELTA,
    correctness_findings=[finding(line=2, shadow="HIGH", summary="in delta high"),
                          finding(line=4, shadow="HIGH", summary="outside delta high")],
    review_findings=[{"severity": "MEDIUM", "finding": "in delta medium", "location": "a.py:11"},
                     {"severity": "HIGH", "finding": "outside review high", "location": "a.py:12"}])
r, out = run(delta_gates, human=False, cwd=REPO)
expected = verdict_of(delta_gates)
rc = review_calls()
review = rc[0]["input"] if len(rc) == 1 else {}
posted_text = review.get("body", "") + "".join(c.get("body", "") for c in review.get("comments", []))
check("delta: posted, with the same verdict as pre-merge-verdict.py",
      r.returncode == 0 and out.get("verdict") == expected.get("verdict") == "BLOCKING")
check("delta: the findings inside the delta are posted (inline here)",
      all(s in posted_text for s in IN_DELTA) and out.get("inline_comments") == 2)
check("delta: the findings outside the delta are posted nowhere",
      not any(s in posted_text for s in OUT_DELTA))
check("delta: the verdict helper keeps the same finding set",
      all(any(s in f for f in expected.get("blocking_reasons", []) + expected.get("listed_findings", []))
          for s in IN_DELTA)
      and not any(s in f for f in expected.get("blocking_reasons", []) + expected.get("listed_findings", [])
                  for s in OUT_DELTA))
check("delta: the output reports the same delta as the verdict helper",
      out.get("delta") == expected.get("delta") and out.get("delta", {}).get("dropped") == 2)
only_outside = gates(delta=DELTA, correctness_findings=[finding(line=4, shadow="HIGH")])
r, out = run(only_outside, human=False, cwd=REPO)
check("delta: a HIGH outside the delta -> APPROVE in both scripts",
      out.get("verdict") == verdict_of(only_outside).get("verdict") == "APPROVE"
      and review_calls() and review_calls()[0]["input"]["event"] == "APPROVE")
r, out = run(gates(delta={"base": "0" * 40, "head": HEAD}), human=False, cwd=REPO)
check("delta git cannot compute: exit 2, nothing sent", r.returncode == 2 and calls() == [])
r, out = run(gates(), human=False)
check("no delta: no 'delta' and no 'optional' key in the result",
      r.returncode == 0 and "delta" not in out and "optional" not in out)

# --- --medium-low-in-body (#506, #503 D3) ------------------------------------------

print("--- --medium-low-in-body ---")
PR_HEAD = "abcdef0123456789abcdef0123456789abcdef01"
r, out = run(gates(
    correctness_findings=[finding(line=1, shadow="HIGH", summary="high inline"),
                          dict(finding(line=2, shadow="MEDIUM", summary="medium on open"),
                               thread="PRRT_open"),
                          dict(finding(path="a.py", line=12, shadow="LOW", summary="low on rejected"),
                               thread="PRRT_rejected"),
                          dict(finding(line=4, shadow="MEDIUM", summary="medium followup"),
                               followup="bin/x.sh:k1")],
    review_findings=[{"severity": "LOW", "finding": "low review", "location": "a.py:11"},
                     {"severity": "INFO", "finding": "info review", "location": "a.py:10"},
                     {"severity": "HIGH", "finding": "high on thread", "location": "a.py:9",
                      "thread": "PRRT_outdated"}]),
    "--medium-low-in-body", human=False)
rc = review_calls()
review = rc[0]["input"] if len(rc) == 1 else {}
body = review.get("body", "")
comments = review.get("comments", [])
reply_vars = [c["input"]["variables"] for c in graphql_calls("addPullRequestReviewThreadReply")]
optional = body.split("### Optional (not blocking, no thread)", 1)[-1] if "### Optional" in body else ""
check("medium-low: exit 0, the HIGH findings still make it BLOCKING",
      r.returncode == 0 and out.get("verdict") == "BLOCKING" and review.get("event") == "REQUEST_CHANGES")
check("medium-low: only the HIGH finding without a thread is inline",
      [c.get("line") for c in comments] == [1] and "high inline" in comments[0].get("body", ""))
check("medium-low: a HIGH finding on an open thread is still a reply there",
      [v["thread"] for v in reply_vars] == ["PRRT_outdated"])
check("medium-low: no reply on the open thread and no reopen of the rejected one",
      graphql_calls("unresolveReviewThread") == []
      and not any(v["thread"] in ("PRRT_open", "PRRT_rejected") for v in reply_vars))
check("medium-low: the body lists them under Optional with a permalink at the PR head",
      f"https://github.com/owner/repo/blob/{PR_HEAD}/bin/x.sh#L2" in optional
      and f"https://github.com/owner/repo/blob/{PR_HEAD}/a.py#L12" in optional
      and f"https://github.com/owner/repo/blob/{PR_HEAD}/a.py#L11" in optional
      and f"https://github.com/owner/repo/blob/{PR_HEAD}/a.py#L10" in optional
      and "low review" in optional and "info review" in optional)
check("medium-low: a listed finding that names a thread keeps its thread id",
      "medium on open" in optional and "PRRT_open" in optional and "PRRT_rejected" in optional)
followup_part = body.split("### Out of scope: follow-up issues", 1)[-1].split("###", 1)[0]
check("medium-low: a MEDIUM follow-up is under the follow-up heading with its permalink",
      "medium followup" in followup_part and "bin/x.sh:k1" in followup_part
      and f"blob/{PR_HEAD}/bin/x.sh#L4" in followup_part and "medium followup" not in optional)
check("medium-low: the PR head is read once, and the output counts the optional findings",
      len(head_calls()) == 1 and out.get("optional") == 4)

r, out = run(gates(delta=DELTA, correctness_findings=[finding(line=3, shadow="LOW", summary="lowd")]),
             "--medium-low-in-body", human=False, cwd=REPO)
body = review_calls()[0]["input"]["body"] if review_calls() else ""
check("medium-low with a delta: the permalink is at delta.head, the PR head is not read",
      r.returncode == 0 and f"blob/{HEAD}/bin/x.sh#L3" in body and head_calls() == [])
r, out = run(gates(correctness_findings=[finding(line=2, shadow="HIGH")]), "--medium-low-in-body",
             human=False)
check("medium-low with only HIGH findings: the PR head is not read, the finding is inline",
      r.returncode == 0 and head_calls() == [] and out.get("inline_comments") == 1
      and out.get("optional") == 0)
r, out = run(gates(correctness_findings=[finding(line=2, shadow="MEDIUM")]), "--medium-low-in-body",
             human=False, env_extra={"STUB_FAIL": "head"})
check("medium-low: an unreadable PR head is exit 3, stage head, no review posted",
      r.returncode == 3 and out.get("stage") == "head" and review_calls() == [])
r, out = run(gates(correctness_findings=[finding(line=2, shadow="MEDIUM", summary="still inline")]),
             human=False)
check("without --medium-low-in-body a MEDIUM finding on the diff is still inline",
      out.get("inline_comments") == 1 and head_calls() == [])

# --- post failures: distinct, never a verdict ---------------------------------

print("--- post failures ---")
r, out = run(gates(), human=False, env_extra={"STUB_NO_TOKEN": "1"})
check("no token: exit 3, status post_failed", r.returncode == 3 and out.get("status") == "post_failed")
check("no token: the error carries the token script's message",
      "no GitHub App for owner" in out.get("error", ""))
check("no token: no verdict and no event in the result", "verdict" not in out and "event" not in out)
check("no token: review_posted false", out.get("review_posted") is False)
check("no token: gh never ran", calls() == [])

r, out = run(gates(), human=False, env_extra={"STUB_FAIL": "files"})
check("PR files unreadable: exit 3, stage files, no review posted",
      r.returncode == 3 and out.get("stage") == "files" and review_calls() == []
      and out.get("review_posted") is False)

r, out = run(gates(), human=False, env_extra={"STUB_FAIL": "review"})
check("review API error: exit 3, stage review, review_posted false",
      r.returncode == 3 and out.get("stage") == "review" and out.get("review_posted") is False)
check("review API error: the gh error is reported", "HTTP 422" in out.get("error", ""))
check("review API error: no verdict in the result", "verdict" not in out)

r, out = run(gates(escalation={"hits": [ESC_HIT], "linked_issues": [{"number": 7, "labels": []}]}),
             env_extra={"STUB_FAIL": "label"})
check("label error after the review: exit 3, stage label",
      r.returncode == 3 and out.get("stage") == "label")
check("label error after the review: review_posted true with its URL",
      out.get("review_posted") is True and out.get("review_url", "").endswith("pullrequestreview-9001"))
check("label error: no verdict in the result", "verdict" not in out)

# --- invalid input --------------------------------------------------------------

print("--- invalid input ---")
r, out = run({"repo": "owner/repo", "pr": None, "branch": "issue-1-x"}, human=False)
check("no PR number: exit 2, nothing posted", r.returncode == 2 and calls() == [])
r, out = run({"pr": 42}, human=False)
check("no repo: exit 2, nothing posted", r.returncode == 2 and calls() == [])
r, out = run(gates(acceptence=[]), human=False)
check("gates invalid for the verdict helper: exit 2, nothing posted",
      r.returncode == 2 and calls() == [])
r, out = run(gates(), raw_args=["--gates", str(TMP / "gates.json")])
check("missing --body: exit 2", r.returncode == 2 and calls() == [])
r, out = run(gates(), raw_args=["--gates", str(TMP / "none.json"), "--body", str(REPORT_FILE)])
check("unreadable gates file: exit 2", r.returncode == 2 and calls() == [])

# --- CLI ------------------------------------------------------------------------

print("--- CLI ---")
r = subprocess.run([sys.executable, str(SCRIPT_PATH), "--help"], capture_output=True, text=True)
check("--help exits 0", r.returncode == 0)
check("--help documents the exit codes and the result statuses",
      "Exit codes" in r.stdout and "post_failed" in r.stdout and "needs-human" in r.stdout)
check("--help documents --medium-low-in-body, its permalink and the delta",
      "--medium-low-in-body" in r.stdout and "#L<line>" in r.stdout
      and "Optional (not" in r.stdout and '"delta"' in r.stdout)

tmp.cleanup()

print(f"\nResults: {passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
