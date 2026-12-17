#!/usr/bin/env python3
"""
/pre-merge --post: submit the gate report as one PR review under the review
GitHub App of the repo's owner (#296).

Usage:
  pre-merge-post.py --gates <file> --body <file> [--human <file>] [--medium-low-in-body]

  --gates  the input of pre-merge-verdict.py (repo and pr required). The
           verdict is recomputed from it with that helper's own rules, so the
           posted review cannot disagree with the report. Nothing is appended
           to the findings log: the verdict run already did that. With
           "delta" (a delta review, /pre-merge --since, #506) the findings
           are first narrowed with that helper's narrow_to_delta, the same
           function, run in the current directory: a finding not on a line
           of git diff <base>..<head> is neither posted nor listed.
  --body   the gate report (markdown) that becomes the review body
  --human  required when the verdict is HUMAN: a JSON list of decisions,
           [{"question": "...", "options": ["A: ...", "B: ..."],
             "recommendation": "..."}], at least one, two options or more each
  --medium-low-in-body
           (#506, #503 D3) a MEDIUM/LOW finding (a /code-review shadow
           severity MEDIUM or LOW, a /review MEDIUM, LOW or INFO) gets no
           inline comment, no thread reply and no reopen of a rejected
           thread, so it opens no review round. The body lists it with a
           permalink https://github.com/<repo>/blob/<head sha>/<path>#L<line>
           (and its thread id, when it names one): under the follow-up
           heading when it has "followup", otherwise under "Optional (not
           blocking, no thread)". The head sha is delta.head of the gates
           file, else the PR's head sha (one more call, stage head). A
           HIGH/CRITICAL finding is posted as without the option.

Every GitHub call runs as `gh-app-token.sh --repo <repo> -- gh api ...`
(PRE_MERGE_TOKEN_SCRIPT overrides the script path), so the review shows as
`<app-name>[bot]`, never as the user.

What one run does:
  1. read the PR's changed files (paginated) to learn which lines are on the diff
  2. submit ONE review: event from REVIEW_EVENTS of pre-merge-verdict.py
     (APPROVE -> APPROVE, BLOCKING -> REQUEST_CHANGES, HUMAN -> COMMENT).
     Every finding with a file and a line on the diff (a /code-review finding,
     or a /review finding whose location is file:line) is an inline comment of
     that review; findings with a file but no diff line are listed in the body,
     because GitHub rejects the whole review for one comment off the diff.
  3. A finding with "thread": "<review thread id>" (from `pr-review-threads.py
     list`) that is still open gets no new inline comment (#378): after the
     review, it is a reply on that thread (pr-review-threads.py, so the reply
     starts with the `<!-- queue-runner -->` marker), and the review body
     lists it with the thread id. A thread that is no longer open is ignored:
     the finding is posted as one without a thread. The open threads are read
     only when a finding names one. A failed reply does not stop the replies
     to the other threads.
     The threads are read with `list --rejected` (#444): a finding whose
     thread is a resolved review-app thread the queue runner rejected gets
     the same reply there, the thread unresolved first, so the next
     round sees the disagreement; the body lists it as a rejected thread
     that the reply after the review reopens (a failed reopen or reply is
     exit 3, stage thread, naming the thread).
     A finding with "followup" (#379, out of the PR's scope) gets neither an
     inline comment nor a thread reply: the body lists it under "Out of
     scope: follow-up issues", and pr-followup.py files the issue and
     answers its thread.
  4. HUMAN only: add the label needs-human to the PR and to every linked issue
     (escalation.linked_issues of the gates file), after the review is in and
     before the thread replies of step 3, so a failed reply cannot leave a
     HUMAN review unlabeled.

Result, one JSON object on stdout (exit 0 and 3):

  posted:      {"status": "posted", "verdict": "APPROVE|BLOCKING|HUMAN",
                "event": "APPROVE|REQUEST_CHANGES|COMMENT", "review_id": 1,
                "review_url": "...", "inline_comments": N, "body_findings": N,
                "followups": N, "thread_replies": ["<reply url>", ...],
                "labeled": [<PR>, <issue>, ...],
                "optional": N,             # only with --medium-low-in-body
                "delta": {...}}            # only with "delta", as pre-merge-verdict.py
  post_failed: {"status": "post_failed",
                "stage": "files|head|threads|review|thread|label",
                "error": "...", "review_posted": false|true,
                "review_url": "...", "thread_replies": ["<reply url>", ...]
                (both only when review_posted)}

A post failure is never a verdict: post_failed carries no "verdict" or
"event", so a caller cannot mistake it for one. review_posted true means the
review is on the PR but a thread reply (stage thread) or a label (stage
label) is missing; thread_replies lists the replies that did go out, and
"error" names every thread whose reply failed. A missing app or
token surfaces as a failure of the first call (stage files), with the token
script's message in "error".

Exit codes:
  0  posted: the review is on the PR, and for HUMAN every label is set
  2  usage error or invalid input (no PR number, invalid gates, a "delta"
     git cannot compute, HUMAN without a valid --human); nothing was sent,
     stderr says why, stdout is empty
  3  post_failed: no token, or a GitHub API error; see the JSON result
"""

import argparse
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
from collections import namedtuple
from pathlib import Path

BIN_DIR = Path(__file__).resolve().parent
VERDICT_SCRIPT = BIN_DIR / "pre-merge-verdict.py"
THREADS_SCRIPT = BIN_DIR / "pr-review-threads.py"
TOKEN_SCRIPT_ENV = "PRE_MERGE_TOKEN_SCRIPT"
DEFAULT_TOKEN_SCRIPT = BIN_DIR / "gh-app-token.sh"

STATUS_POSTED = "posted"
STATUS_POST_FAILED = "post_failed"
STAGE_FILES = "files"
STAGE_HEAD = "head"
STAGE_REVIEW = "review"
STAGE_LABEL = "label"
STAGE_THREADS = "threads"
STAGE_THREAD = "thread"

# A finding may name the open review thread that already raises it (#378).
THREAD_KEY = "thread"
REREVIEW_PREFIX = "Still applies at this re-review:"
FOLLOWUP_HEADING = "Out of scope: follow-up issues (not blocking, see the PR's Follow-ups)"
# --medium-low-in-body (#506): a MEDIUM/LOW finding without "followup" goes here.
OPTIONAL_HEADING = "Optional (not blocking, no thread)"
PERMALINK = "https://github.com/{repo}/blob/{sha}/{path}"
PERMALINK_LINE = "#L{line}"

EXIT_POSTED = 0
EXIT_INVALID = 2
EXIT_POST_FAILED = 3

DIFF_SIDE = "RIGHT"
MIN_OPTIONS = 2
# GitHub refuses a review body above 65536 characters; keep room for the
# truncation note.
MAX_BODY = 65000
ERROR_LINES = 5


def _load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


V = _load_module("pre_merge_verdict", VERDICT_SCRIPT)
T = _load_module("pr_review_threads", THREADS_SCRIPT)


class PostFailed(Exception):
    def __init__(self, stage, error, review=None, thread_replies=None):
        super().__init__(error)
        self.stage, self.error, self.review = stage, error, review
        self.thread_replies = thread_replies or []


# --- input ----------------------------------------------------------------------

def load_json(path, what):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError) as exc:
        raise V.Invalid(f"cannot read {what} '{path}': {exc}")
    except ValueError as exc:
        raise V.Invalid(f"{what} '{path}' is not valid JSON: {exc}")


def validate_target(gates):
    repo = gates.get("repo")
    if not isinstance(repo, str) or "/" not in repo:
        raise V.Invalid("'repo' (owner/name) is required to post")
    pr = gates.get("pr")
    if not isinstance(pr, int) or isinstance(pr, bool) or pr <= 0:
        raise V.Invalid("'pr' (a PR number) is required to post; without a PR there is nothing to review")
    numbers = []
    for issue in gates.get("escalation", {}).get("linked_issues", []):
        number = issue.get("number")
        if not isinstance(number, int) or isinstance(number, bool) or number <= 0:
            raise V.Invalid("linked issue: 'number' must be a positive integer")
        numbers.append(number)
    return repo, pr, numbers


def validate_human(decisions):
    if not isinstance(decisions, list) or not decisions:
        raise V.Invalid("--human must be a non-empty JSON list of decisions")
    for d in decisions:
        if not isinstance(d, dict):
            raise V.Invalid("--human: each decision must be an object")
        for key in ("question", "recommendation"):
            if not isinstance(d.get(key), str) or not d[key].strip():
                raise V.Invalid(f"--human: each decision needs a non-empty '{key}'")
        options = d.get("options")
        if (not isinstance(options, list) or len(options) < MIN_OPTIONS
                or not all(isinstance(o, str) and o.strip() for o in options)):
            raise V.Invalid(f"--human: each decision needs at least {MIN_OPTIONS} options")


# --- findings and the diff --------------------------------------------------------

# One finding to post. linked: path is a file of the repo (a permalink can
# point at it); minor: MEDIUM/LOW (INFO too for /review), never blocking.
Finding = namedtuple("Finding", "path line inline listed thread followup linked minor")


def validate_threads(gates):
    """The optional "thread" of a finding: a non-empty review thread id."""
    for key in ("correctness_findings", "review_findings"):
        for f in gates.get(key, []):
            thread = f.get(THREAD_KEY)
            if thread is not None and (not isinstance(thread, str) or not thread.strip()):
                raise V.Invalid(f"{key}: '{THREAD_KEY}' must be a non-empty review thread id")


def collect_findings(gates):
    """Every finding with a file, a thread or a follow-up key, as a Finding."""
    found = []
    for f in gates.get(V.CORRECTNESS_KIND, []):
        path, line = V.finding_position(V.CORRECTNESS_KIND, f)
        text = (f"**Correctness** (`/code-review`, shadow severity {f['shadow_severity']}): "
                f"{f.get('summary', '')}")
        if f.get("failure_scenario"):
            text += f"\n\nFailure scenario: {f['failure_scenario']}"
        found.append(Finding(path, line, text, f"correctness: {f.get('summary', '')}",
                             f.get(THREAD_KEY), f.get(V.FOLLOWUP_KEY), True,
                             f["shadow_severity"] not in V.CORRECTNESS_BLOCKING))
    for f in gates.get(V.REVIEW_KIND, []):
        path, line = V.finding_position(V.REVIEW_KIND, f)
        if path or f.get(THREAD_KEY) or f.get(V.FOLLOWUP_KEY):
            found.append(Finding(path or str(f.get("location") or "-"), line,
                                 f"**/review {f['severity']}**: {f.get('finding', '')}",
                                 f"/review {f['severity']}: {f.get('finding', '')}",
                                 f.get(THREAD_KEY), f.get(V.FOLLOWUP_KEY), path is not None,
                                 f["severity"] not in V.REVIEW_BLOCKING))
    return found


def permalink(repo, sha, finding):
    """The blob URL of a finding's file (and line) at sha, or "" when it names no file."""
    if not finding.linked:
        return ""
    url = PERMALINK.format(repo=repo, sha=sha, path=finding.path)
    return url + PERMALINK_LINE.format(line=finding.line) if finding.line else url


def parse_pages(text):
    """The items of `gh api --paginate`: one or more JSON arrays, concatenated."""
    decoder, items, pos = json.JSONDecoder(), [], 0
    while True:
        while pos < len(text) and text[pos].isspace():
            pos += 1
        if pos >= len(text):
            return items
        value, pos = decoder.raw_decode(text, pos)
        items.extend(value if isinstance(value, list) else [value])


def diff_lines(files):
    """{path: set of right-side line numbers a review comment may point at}."""
    return {f.get("filename"): V.patch_lines(f.get("patch")) for f in files}


# --- review body ------------------------------------------------------------------

def bullet_list(items):
    return "\n".join(f"- {i}" for i in items)


def human_section(decisions, reasons):
    parts = ["### Needs a human decision", ""]
    for n, d in enumerate(decisions, 1):
        parts += [f"**Question {n}:** {d['question']}", "", "Options:",
                  bullet_list(d["options"]), "", f"**Recommendation:** {d['recommendation']}", ""]
    if reasons:
        parts += ["Why:", bullet_list(reasons), ""]
    return "\n".join(parts)


def build_body(result, report, decisions, off_diff, on_thread=(), followups=(), optional=()):
    verdict, event = result["verdict"], V.REVIEW_EVENTS[result["verdict"]]
    head = [f"**/pre-merge verdict: {verdict}** (review event `{event}`)", ""]
    if verdict == V.HUMAN:
        head.append(human_section(decisions, result["human_reasons"]))
    if result["blocking_reasons"]:
        head += ["### Blocking", bullet_list(result["blocking_reasons"]), ""]
    tail = []
    if off_diff:
        tail = ["", "### Findings not on a line of the diff", bullet_list(off_diff)]
    if on_thread:
        tail += ["", "### Findings on an open review thread (replied there, no new thread)",
                 bullet_list(on_thread)]
    if followups:
        tail += ["", f"### {FOLLOWUP_HEADING}", bullet_list(followups)]
    if optional:
        tail += ["", f"### {OPTIONAL_HEADING}", bullet_list(optional)]
    fixed ="\n".join(head) + "\n---\n\n"
    tail_text = "\n".join(tail)
    room = MAX_BODY - len(fixed) - len(tail_text)
    note = "\n\n(report truncated: GitHub limits the review body)"
    if len(report) > room:
        report = report[:max(room - len(note), 0)] + note
    return fixed + report.rstrip() + "\n" + tail_text


# --- GitHub -----------------------------------------------------------------------

def gh_api(repo, stage, *args, payload=None):
    """Run `gh api <args>` under the app token; returns stdout or raises PostFailed."""
    token_script = os.environ.get(TOKEN_SCRIPT_ENV) or str(DEFAULT_TOKEN_SCRIPT)
    with tempfile.TemporaryDirectory(prefix="pre-merge-post.") as work:
        cmd = [token_script, "--repo", repo, "--", "gh", "api", *args]
        if payload is not None:
            body_file = Path(work) / "request.json"
            body_file.write_text(json.dumps(payload), encoding="utf-8")
            cmd += ["--input", str(body_file)]
        try:
            r = subprocess.run(cmd, capture_output=True, text=True)
        except OSError as exc:
            raise PostFailed(stage, f"cannot run {token_script}: {exc}")
    if r.returncode != 0:
        lines = [l for l in r.stderr.splitlines() if l.strip()]
        error = " | ".join(lines[-ERROR_LINES:]) or f"exit {r.returncode}, no message"
        raise PostFailed(stage, error)
    return r.stdout


def head_sha(repo, pr):
    """The PR's head commit, for the permalinks of --medium-low-in-body."""
    try:
        sha = json.loads(gh_api(repo, STAGE_HEAD, f"repos/{repo}/pulls/{pr}"))["head"]["sha"]
    except (ValueError, KeyError, TypeError) as exc:
        raise PostFailed(STAGE_HEAD, f"unreadable answer for the PR head: {exc}")
    if not isinstance(sha, str) or not V.SHA.match(sha):
        raise PostFailed(STAGE_HEAD, f"the PR head is no commit sha: {sha!r}")
    return sha


def post(repo, pr, issues, result, report, decisions, gates, medium_low_in_body=False, sha=None):
    """Submit the review. medium_low_in_body: MEDIUM/LOW findings go into the
    body with a permalink at sha (the PR head when None), never on a thread."""
    try:
        files = parse_pages(gh_api(repo, STAGE_FILES, "--paginate",
                                   f"repos/{repo}/pulls/{pr}/files?per_page=100"))
    except ValueError as exc:
        raise PostFailed(STAGE_FILES, f"unreadable answer for the PR files: {exc}")
    on_diff = diff_lines(files)
    findings = collect_findings(gates)

    def in_body(f):
        # A MEDIUM/LOW finding under --medium-low-in-body starts no thread activity (#503 D3).
        return medium_low_in_body and f.minor

    if sha is None and any(in_body(f) for f in findings):
        sha = head_sha(repo, pr)
    run_thread = thread_runner(repo)
    open_ids, rejected_ids = set(), set()
    if any(f.thread and not f.followup and not in_body(f) for f in findings):
        try:
            threads = T.list_threads(run_thread, repo, pr, rejected=True)
        except T.ThreadsFailed as exc:
            raise PostFailed(STAGE_THREADS, exc.error)
        open_ids = {t["id"] for t in threads if not t["resolved"]}
        rejected_ids = {t["id"] for t in threads if t["resolved"]}

    comments, off_diff, on_thread, replies, followups, optional = [], [], [], [], [], []
    for f in findings:
        path, line, inline, thread = f.path, f.line, f.inline, f.thread
        where = f"`{path}{f':{line}' if line else ''}` {f.listed}"
        if in_body(f):
            link = permalink(repo, sha, f)
            where += (f" (thread `{thread}`)" if thread else "") + (f" {link}" if link else "")
        if f.followup:
            # Out of the PR's scope (#379): pr-followup.py files the issue and
            # answers the thread; the review neither comments nor replies.
            followups.append(f"{where} (follow-up `{f.followup}`)")
        elif in_body(f):
            optional.append(where)
        elif thread in open_ids:
            # An open thread already raises it: reply there, open no new thread.
            on_thread.append(f"{where} (thread `{thread}`)")
            replies.append((thread, f"{REREVIEW_PREFIX}\n\n{inline}", False))
        elif thread in rejected_ids:
            # The runner rejected and resolved it, yet this review still holds it
            # (#444, D2): answer there and reopen it, so the disagreement is open.
            # The review is posted before the reply, so the body states the
            # intent, not a reopen that may still fail (exit 3, stage thread).
            on_thread.append(f"{where} (rejected thread `{thread}`, "
                            "reopened with a thread reply after this review)")
            replies.append((thread, f"{REREVIEW_PREFIX}\n\n{inline}", True))
        elif line is not None and line in on_diff.get(path, ()):
            comments.append({"path": path, "line": line, "side": DIFF_SIDE, "body": inline})
        else:
            off_diff.append(where)

    event = V.REVIEW_EVENTS[result["verdict"]]
    request = {"event": event, "body": build_body(result, report, decisions, off_diff, on_thread,
                                                  followups, optional),
               "comments": comments}
    answer = gh_api(repo, STAGE_REVIEW, "-X", "POST", f"repos/{repo}/pulls/{pr}/reviews",
                    payload=request)
    try:
        review = json.loads(answer)
    except ValueError:
        review = {}

    # The labels before the replies: a human acts on needs-human, while a
    # missing reply only repeats what the review already says.
    labeled = []
    if result["verdict"] == V.HUMAN:
        for number in dict.fromkeys([pr, *issues]):
            try:
                gh_api(repo, STAGE_LABEL, "-X", "POST", f"repos/{repo}/issues/{number}/labels",
                       payload={"labels": [V.HUMAN_LABEL]})
            except PostFailed as exc:
                exc.review = review
                raise
            labeled.append(number)

    # One failed reply does not stop the others; the failure names every
    # failed thread and the replies already posted.
    reply_urls, reply_errors = [], []
    for thread, text, reopen in replies:
        try:
            reply_urls.append(T.reply(run_thread, thread, text, reopen=reopen)["reply_url"])
        except (T.ThreadsFailed, PostFailed) as exc:
            reply_errors.append(f"thread {thread}: {exc.error}")
    if reply_errors:
        raise PostFailed(STAGE_THREAD, " | ".join(reply_errors), review=review,
                         thread_replies=reply_urls)

    out = {"status": STATUS_POSTED, "verdict": result["verdict"], "event": event,
           "review_id": review.get("id"), "review_url": review.get("html_url", ""),
           "inline_comments": len(comments), "body_findings": len(off_diff),
           "followups": len(followups), "thread_replies": reply_urls, "labeled": labeled}
    if medium_low_in_body:
        out["optional"] = len(optional)
    return out


def thread_runner(repo):
    """run(stage, payload) for pr-review-threads.py: GraphQL under the app token."""
    def run(stage, payload):
        own_stage = STAGE_THREADS if stage == T.STAGE_LIST else STAGE_THREAD
        return gh_api(repo, own_stage, "graphql", payload=payload)
    return run


# --- CLI ----------------------------------------------------------------------------

def main(argv=None):
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--gates", required=True, help="input file of pre-merge-verdict.py")
    parser.add_argument("--body", required=True, help="gate report (markdown), the review body")
    parser.add_argument("--human", help="JSON decisions; required for a HUMAN verdict")
    parser.add_argument("--medium-low-in-body", action="store_true",
                        help="MEDIUM/LOW findings only in the body, with a permalink; no thread")
    args = parser.parse_args(argv)

    try:
        gates = load_json(args.gates, "gates file")
        V.validate(gates)
        repo, pr, issues = validate_target(gates)
        validate_threads(gates)
        gates, delta = V.narrow_to_delta(gates)
        try:
            report = Path(args.body).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise V.Invalid(f"cannot read the report '{args.body}': {exc}")
        result = V.evaluate(gates)
        decisions = []
        if result["verdict"] == V.HUMAN:
            if not args.human:
                raise V.Invalid("the verdict is HUMAN: --human with question, options and "
                                "recommendation is required")
            decisions = load_json(args.human, "--human file")
            validate_human(decisions)
    except V.Invalid as exc:
        print(f"pre-merge-post: invalid input: {exc}", file=sys.stderr)
        return EXIT_INVALID

    try:
        out = post(repo, pr, issues, result, report, decisions, gates,
                   medium_low_in_body=args.medium_low_in_body,
                   sha=delta["head"] if delta else None)
        if delta is not None:
            out["delta"] = delta
    except PostFailed as exc:
        out = {"status": STATUS_POST_FAILED, "stage": exc.stage, "error": exc.error,
               "review_posted": exc.review is not None}
        if exc.review is not None:
            out["review_url"] = exc.review.get("html_url", "")
            out["thread_replies"] = exc.thread_replies
        print(json.dumps(out, indent=2))
        return EXIT_POST_FAILED
    print(json.dumps(out, indent=2))
    return EXIT_POSTED


if __name__ == "__main__":
    sys.exit(main())
