#!/usr/bin/env python3
"""
The /pre-merge verdict: one fixed mapping from gate results to APPROVE,
BLOCKING or HUMAN, plus the shadow-severity measurement log (#295).

Usage:
  pre-merge-verdict.py [--input <file>]

Reads one JSON object from <file> (default: stdin), prints one JSON object on
stdout. /pre-merge calls it after its gates; /pre-merge --post reuses it, so
the rules live here and nowhere else.

Input (every section is optional; an absent section counts as empty; an
unknown top-level key is an error, so a typo cannot drop a gate):

  {
    "repo": "owner/name",
    "pr": 295,                         # or null; then "branch" is required
    "branch": "issue-295-...",
    "escalation": {
      "hits": [{"category": "interface", "file": "bin/x.sh", "reason": "..."}],
      "linked_issues": [{"number": 295, "labels": ["approved:interface"]}]
    },
    "acceptance": [{"criterion": "...", "status": "VERIFIED|NOT MET|UNVERIFIABLE"}],
    "runtime": [{"check": "...", "status": "PASS|WARN|FAIL|SKIP", "detail": "..."}],
    "tests": {"passed": 10, "failed": 0, "skipped": 0},
    "review_findings": [{"severity": "CRITICAL|HIGH|MEDIUM|LOW|INFO",
                         "finding": "...", "location": "file:line"}],
    "correctness_findings": [{"file": "...", "line": 12, "summary": "...",
                              "failure_scenario": "...",
                              "shadow_severity": "HIGH|MEDIUM|LOW"}],
    "delta": {"base": "<sha>", "head": "<sha>"}   # only for /pre-merge --since
  }

  "delta" (#506) makes it a delta review: before anything else, every finding
  of either review that is not about `git diff <base>..<head>` is dropped, so
  it neither blocks nor is listed nor logged. A /code-review finding counts by
  its file and line, a /review finding by a "location" of the form file:line
  or file. A finding is kept when it is on a line added or changed there (a
  pure deletion counts the two lines around it; the diff always uses the a/
  and b/ prefixes, whatever the git config says); one without a line when its
  file is in that diff; one without a file (a
  /review location "-" or empty) always (#515). git runs in the current
  directory, the checked-out tree under review; base and head are commit
  shas (7 to 40 lowercase hex). A delta that git cannot compute is invalid
  input (exit 2). pre-merge-post.py narrows its gates with the same function
  (narrow_to_delta), so both see the same findings. The output then carries
  "delta": {"base", "head", "dropped": N,
            "line": "N findings outside <base>..<head> dropped (delta review)"}.
  Without "delta" nothing is dropped and the output has no "delta" key.

  Either kind of finding may carry "followup": "<key>" (#379): the reviewer
  judged it clearly outside the PR's scope, and it becomes a follow-up issue
  (pr-followup.py, the key is its --key). Such a finding never blocks,
  whatever its severity: it goes to "followup_findings", not to
  "blocking_reasons" or "listed_findings".

escalation.hits are the lines of escalation-check.sh (categories 1 to 4,
keys permissions, leakage, interface, global) plus category 5 as "scope". A
hit is approved, and does not escalate, when there is at least one linked
issue and every linked issue carries `approved:<category>`. Scope is never
approved by a label.

Mapping, top to bottom; HUMAN wins over BLOCKING, whose reasons stay listed:

  HUMAN     an unapproved escalation hit, an UNVERIFIABLE AC, a runtime FAIL
  BLOCKING  a /code-review finding with HIGH shadow severity, a /review
            CRITICAL or HIGH finding, a failed test, a NOT MET AC
  APPROVE   otherwise; MEDIUM/LOW /code-review findings and MEDIUM/LOW/INFO
            /review findings are listed anyway, under every verdict

Review event of each verdict, for /pre-merge --post (pre-merge-post.py):
APPROVE -> APPROVE, BLOCKING -> REQUEST_CHANGES, HUMAN -> COMMENT plus the
label needs-human.

The shadow severity of a /code-review finding decides whether it blocks (#374):
HIGH blocks, MEDIUM and LOW are downgraded to listed findings. Every finding
is logged with it, so the log shows what the downgrade let through. A finding
with "followup" (#379) never blocks and is counted as routed (K), not as
downgraded (N); the part in brackets of the line appears only when K > 0, and
M - N - K correctness findings block.

Output:

  {
    "verdict": "APPROVE|BLOCKING|HUMAN",
    "review_event": "APPROVE|REQUEST_CHANGES|COMMENT",
    "human_reasons": ["..."],
    "blocking_reasons": ["..."],
    "listed_findings": ["..."],          # /code-review MEDIUM/LOW, /review MEDIUM/LOW/INFO
    "followup_findings": ["..."],        # any finding with "followup", never blocking
    "approved_escalations": ["..."],
    "correctness": {"total": M, "downgraded": N, "followups": K,
                    "line": "N of M correctness findings downgraded (MEDIUM/LOW: listed, not blocking)[, K routed to follow-ups (not blocking)]"},
    "delta": {"base": "...", "head": "...", "dropped": N, "line": "..."},  # only with "delta"
    "log": {"path": "...", "rows": M, "written": true}
  }

Measurement log: one row per /code-review finding is appended to
~/.claude/pre-merge-findings.tsv (PRE_MERGE_FINDINGS_LOG overrides the path):
date (UTC timestamp), repo, PR number or branch, file:line, shadow severity,
verdict of the run. A new or empty file gets the header line first; appending
keeps the file's mode. A log that cannot be written is a warning on stderr
and "written": false, never a lost verdict.

Exit codes:
  0  verdict printed
  2  usage error, or the input is unreadable or invalid, or git cannot
     compute its "delta" (no verdict printed)
"""

import argparse
import itertools
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_LOG = Path.home() / ".claude" / "pre-merge-findings.tsv"
LOG_ENV = "PRE_MERGE_FINDINGS_LOG"
LOG_COLUMNS = ("date", "repo", "pr_or_branch", "location", "shadow_severity", "verdict")

APPROVE = "APPROVE"
BLOCKING = "BLOCKING"
HUMAN = "HUMAN"

# The PR review event of each verdict, for /pre-merge --post (#296).
# HUMAN neither approves nor blocks: it is a COMMENT plus the label below.
REVIEW_EVENTS = {APPROVE: "APPROVE", BLOCKING: "REQUEST_CHANGES", HUMAN: "COMMENT"}
HUMAN_LABEL = "needs-human"

AC_VERIFIED = "VERIFIED"
AC_NOT_MET = "NOT MET"
AC_UNVERIFIABLE = "UNVERIFIABLE"
AC_STATUSES = (AC_VERIFIED, AC_NOT_MET, AC_UNVERIFIABLE)

RUNTIME_FAIL = "FAIL"
RUNTIME_STATUSES = ("PASS", "WARN", RUNTIME_FAIL, "SKIP")

REVIEW_SEVERITIES = ("CRITICAL", "HIGH", "MEDIUM", "LOW", "INFO")
REVIEW_BLOCKING = ("CRITICAL", "HIGH")

SHADOW_HIGH = "HIGH"
SHADOW_SEVERITIES = (SHADOW_HIGH, "MEDIUM", "LOW")
# Only these /code-review shadow severities block; the rest are listed (#374).
CORRECTNESS_BLOCKING = (SHADOW_HIGH,)

APPROVED_LABEL_PREFIX = "approved:"
# Category 5 of docs/escalation-list.md: judgment, never approved by a label.
SCOPE_CATEGORY = "scope"

TOP_LEVEL_KEYS = ("repo", "pr", "branch", "escalation", "acceptance", "runtime",
                  "tests", "review_findings", "correctness_findings", "delta")
TEST_COUNT_KEYS = ("passed", "failed", "skipped")
CORRECTNESS_KIND = "correctness_findings"
REVIEW_KIND = "review_findings"
FINDING_KINDS = (REVIEW_KIND, CORRECTNESS_KIND)
# A finding outside the PR's scope, tracked in a follow-up issue (#379).
FOLLOWUP_KEY = "followup"

# Delta review (#506, /pre-merge --since): findings outside git diff base..head are dropped.
DELTA_KEY = "delta"
DELTA_ENDS = ("base", "head")
SHA = re.compile(r"^[0-9a-f]{7,40}$")
DIFF_OLD_PREFIX = "a/"
DIFF_NEW_PREFIX = "b/"
# The prefixes are pinned (#515): diff.noprefix or diff.mnemonicPrefix in the
# user's config would otherwise change what "+++ " lines start with.
GIT_DIFF = ("git", "-c", "core.quotePath=false", "diff", "--no-color", "--no-ext-diff",
            "--unified=0", f"--src-prefix={DIFF_OLD_PREFIX}", f"--dst-prefix={DIFF_NEW_PREFIX}")
DIFF_FILE_HEADER = "diff --git "
DIFF_NEW_PATH = "+++ "
DIFF_NO_FILE = "/dev/null"
HUNK_HEADER = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")
# A /review finding's location on a line: "path:line".
LOCATION = re.compile(r"^(?P<path>.+?):(?P<line>\d+)$")
# A /review location that names no file.
NO_LOCATION = "-"

EXIT_OK = 0
EXIT_INVALID = 2


class Invalid(Exception):
    pass


# --- validation ---------------------------------------------------------------

def _list(data, key):
    value = data.get(key, [])
    if not isinstance(value, list) or not all(isinstance(v, dict) for v in value):
        raise Invalid(f"'{key}' must be a list of objects")
    return value


def _choice(item, key, allowed, where):
    value = item.get(key)
    if value not in allowed:
        raise Invalid(f"{where}: '{key}' must be one of {', '.join(allowed)}, got {value!r}")
    return value


def _text(item, key, where, required=False):
    value = item.get(key, "")
    if value is None:
        value = ""
    if not isinstance(value, (str, int)):
        raise Invalid(f"{where}: '{key}' must be a string")
    value = str(value)
    if required and not value:
        raise Invalid(f"{where}: '{key}' is required")
    return value


def validate(data):
    if not isinstance(data, dict):
        raise Invalid("input must be a JSON object")
    unknown = sorted(set(data) - set(TOP_LEVEL_KEYS))
    if unknown:
        raise Invalid(f"unknown key(s): {', '.join(unknown)}")
    if data.get("pr") in (None, "") and not data.get("branch"):
        raise Invalid("either 'pr' or 'branch' is required")

    escalation = data.get("escalation", {})
    if not isinstance(escalation, dict):
        raise Invalid("'escalation' must be an object")
    for hit in _list(escalation, "hits"):
        _text(hit, "category", "escalation hit", required=True)
    for issue in _list(escalation, "linked_issues"):
        labels = issue.get("labels", [])
        if not isinstance(labels, list) or not all(isinstance(l, str) for l in labels):
            raise Invalid("linked issue: 'labels' must be a list of strings")

    for ac in _list(data, "acceptance"):
        _choice(ac, "status", AC_STATUSES, "acceptance")
    for check in _list(data, "runtime"):
        _choice(check, "status", RUNTIME_STATUSES, "runtime")
    for f in _list(data, "review_findings"):
        _choice(f, "severity", REVIEW_SEVERITIES, "review finding")
    for f in _list(data, "correctness_findings"):
        _text(f, "file", "correctness finding", required=True)
        _choice(f, "shadow_severity", SHADOW_SEVERITIES, "correctness finding")
    for kind in FINDING_KINDS:
        for f in data.get(kind, []):
            key = f.get(FOLLOWUP_KEY)
            if key is not None and (not isinstance(key, str) or not key.strip()):
                raise Invalid(f"{kind}: '{FOLLOWUP_KEY}' must be a non-empty follow-up key")

    tests = data.get("tests", {})
    if not isinstance(tests, dict):
        raise Invalid("'tests' must be an object")
    for key in TEST_COUNT_KEYS:
        value = tests.get(key, 0)
        if not isinstance(value, int) or isinstance(value, bool) or value < 0:
            raise Invalid(f"tests: '{key}' must be a non-negative integer")

    if DELTA_KEY in data:
        delta = data[DELTA_KEY]
        if not isinstance(delta, dict) or set(delta) != set(DELTA_ENDS):
            raise Invalid(f"'{DELTA_KEY}' must be an object with exactly "
                          f"{' and '.join(repr(e) for e in DELTA_ENDS)}")
        for end in DELTA_ENDS:
            if not isinstance(delta[end], str) or not SHA.match(delta[end]):
                raise Invalid(f"{DELTA_KEY}: '{end}' must be a commit sha "
                              f"(7 to 40 lowercase hex), got {delta[end]!r}")


# --- delta review (#506) ------------------------------------------------------

def positive_line(value):
    """A line number as int, or None when the value is no positive integer."""
    try:
        line = int(value)
    except (TypeError, ValueError):
        return None
    return line if line > 0 else None


def patch_lines(patch, deletion_points=False):
    """The right-side line numbers of one file's unified diff: added lines and
    context lines (a diff made with --unified=0 has no context). With
    deletion_points, for the delta review, a hunk that adds no line (+c,0, a
    pure deletion after line c) also gives the lines around the deletion
    point, c and c+1, the positive ones (#515). Without it the set holds only
    lines a review comment may point at (pre-merge-post.py)."""
    right, current = set(), None
    for row in (patch or "").splitlines():
        header = HUNK_HEADER.match(row)
        if header:
            current = int(header.group(1))
            if deletion_points and header.group(2) == "0":
                right.update(n for n in (current, current + 1) if n > 0)
        elif current is None or row.startswith("-") or row.startswith("\\"):
            continue
        else:
            right.add(current)
            current += 1
    return right


def diff_text_lines(text):
    """{path: set of added or changed lines} of a `git diff --unified=0` output."""
    chunks = []
    for row in text.splitlines():
        if row.startswith(DIFF_FILE_HEADER):
            chunks.append([])
        elif chunks:
            chunks[-1].append(row)
    lines = {}
    for rows in chunks:
        headers = itertools.takewhile(lambda r: not HUNK_HEADER.match(r), rows)
        target = next((r[len(DIFF_NEW_PATH):].rstrip("\t") for r in headers
                       if r.startswith(DIFF_NEW_PATH)), None)
        if target is None or target == DIFF_NO_FILE:
            continue
        if target.startswith(DIFF_NEW_PREFIX):
            target = target[len(DIFF_NEW_PREFIX):]
        lines.setdefault(target, set()).update(patch_lines("\n".join(rows), deletion_points=True))
    return lines


def git_diff_lines(base, head, cwd=None):
    """{path: lines added or changed in git diff base..head}, git run in cwd."""
    span = f"{base}..{head}"
    try:
        r = subprocess.run([*GIT_DIFF, span], cwd=cwd, capture_output=True, text=True)
    except OSError as exc:
        raise Invalid(f"cannot run git for the delta {span}: {exc}")
    if r.returncode != 0:
        error = " ".join(r.stderr.split()) or f"git exit {r.returncode}"
        raise Invalid(f"cannot compute the delta {span}: {error}")
    return diff_text_lines(r.stdout)


def finding_position(kind, finding):
    """(path, line) of a finding; either is None when the finding does not name it.
    A /review location without ":line" is a path; "-" or empty names no path."""
    if kind == CORRECTNESS_KIND:
        return finding["file"], positive_line(finding.get("line"))
    location = str(finding.get("location") or "").strip()
    match = LOCATION.match(location)
    if match:
        return match["path"], int(match["line"])
    return (None, None) if location in ("", NO_LOCATION) else (location, None)


def in_delta(path, line, changed):
    """A finding at (path, line) is about the delta: no path at all, a path
    in it without a line (#515 D1), or a changed line of that path."""
    if path is None:
        return True
    if line is None:
        return path in changed
    return line in changed.get(path, ())


def filter_delta(data, changed):
    """A copy of data without the findings that are not about changed
    ({path: lines}, see in_delta); returns (copy, number of findings dropped)."""
    narrowed, dropped = dict(data), 0
    for kind in FINDING_KINDS:
        if kind not in data:
            continue
        kept = []
        for f in data[kind]:
            if in_delta(*finding_position(kind, f), changed):
                kept.append(f)
            else:
                dropped += 1
        narrowed[kind] = kept
    return narrowed, dropped


def narrow_to_delta(data, cwd=None):
    """The one delta filter of /pre-merge --since, shared with pre-merge-post.py:
    (data narrowed to the lines of git diff base..head, delta report), or
    (data, None) without "delta". Raises Invalid when git cannot diff."""
    delta = data.get(DELTA_KEY)
    if delta is None:
        return data, None
    base, head = delta["base"], delta["head"]
    narrowed, dropped = filter_delta(data, git_diff_lines(base, head, cwd))
    return narrowed, {"base": base, "head": head, "dropped": dropped,
                      "line": f"{dropped} findings outside {base}..{head} dropped (delta review)"}


# --- mapping ------------------------------------------------------------------

def location(finding):
    line = finding.get("line")
    return f"{finding['file']}:{line}" if line not in (None, "") else finding["file"]


def is_approved(category, linked_issues):
    if category == SCOPE_CATEGORY or not linked_issues:
        return False
    label = APPROVED_LABEL_PREFIX + category
    return all(label in issue.get("labels", []) for issue in linked_issues)


def is_followup(finding):
    return bool(finding.get(FOLLOWUP_KEY))


def evaluate(data):
    human, blocking, listed, approved, followup = [], [], [], [], []

    escalation = data.get("escalation", {})
    linked = escalation.get("linked_issues", [])
    for hit in escalation.get("hits", []):
        text = f"escalation {hit['category']}: {hit.get('file') or '-'} ({hit.get('reason') or 'no reason given'})"
        (approved if is_approved(hit["category"], linked) else human).append(text)

    for ac in data.get("acceptance", []):
        if ac["status"] == AC_UNVERIFIABLE:
            human.append(f"AC {AC_UNVERIFIABLE}: {ac.get('criterion', '')}")
        elif ac["status"] == AC_NOT_MET:
            blocking.append(f"AC {AC_NOT_MET}: {ac.get('criterion', '')}")

    for check in data.get("runtime", []):
        if check["status"] == RUNTIME_FAIL:
            detail = f" ({check['detail']})" if check.get("detail") else ""
            human.append(f"runtime {RUNTIME_FAIL}: {check.get('check', '')}{detail}")

    def sort(finding, text, blocks):
        if is_followup(finding):
            followup.append(f"{text} (follow-up {finding[FOLLOWUP_KEY].strip()})")
        else:
            (blocking if blocks else listed).append(text)

    correctness = data.get("correctness_findings", [])
    for f in correctness:
        text = f"correctness {location(f)}: {f.get('summary', '')} (shadow {f['shadow_severity']})"
        sort(f, text, f["shadow_severity"] in CORRECTNESS_BLOCKING)

    for f in data.get("review_findings", []):
        text = f"review {f['severity']}: {f.get('finding', '')} ({f.get('location') or '-'})"
        sort(f, text, f["severity"] in REVIEW_BLOCKING)

    failed = data.get("tests", {}).get("failed", 0)
    if failed:
        blocking.append(f"tests: {failed} failed")

    verdict = HUMAN if human else BLOCKING if blocking else APPROVE
    # Disjoint counts: a follow-up of any severity counts as routed, not as
    # downgraded, so a HIGH one that no longer blocks still shows up.
    routed = sum(is_followup(f) for f in correctness)
    downgraded = sum(f["shadow_severity"] not in CORRECTNESS_BLOCKING and not is_followup(f)
                     for f in correctness)
    line = (f"{downgraded} of {len(correctness)} correctness findings downgraded "
            "(MEDIUM/LOW: listed, not blocking)")
    if routed:
        line += f", {routed} routed to follow-ups (not blocking)"
    return {
        "verdict": verdict,
        "review_event": REVIEW_EVENTS[verdict],
        "human_reasons": human,
        "blocking_reasons": blocking,
        "listed_findings": listed,
        "followup_findings": followup,
        "approved_escalations": approved,
        "correctness": {
            "total": len(correctness),
            "downgraded": downgraded,
            "followups": routed,
            "line": line,
        },
    }


# --- measurement log ----------------------------------------------------------

def _field(value):
    """One TSV field: tabs and newlines would add columns or rows."""
    return " ".join(str(value).split()) if value is not None else ""


def log_rows(data, verdict):
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    target = data.get("pr") if data.get("pr") not in (None, "") else data.get("branch")
    return ["\t".join(_field(v) for v in (stamp, data.get("repo", ""), target, location(f),
                                          f["shadow_severity"], verdict))
            for f in data.get("correctness_findings", [])]


def write_log(path, rows):
    if not rows:
        return True
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        new = not path.exists() or path.stat().st_size == 0
        with path.open("a", encoding="utf-8") as fh:
            if new:
                fh.write("\t".join(LOG_COLUMNS) + "\n")
            fh.write("\n".join(rows) + "\n")
        return True
    except OSError as exc:
        print(f"warning: could not append to the findings log '{path}': {exc}", file=sys.stderr)
        return False


# --- CLI ----------------------------------------------------------------------

def main(argv=None):
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--input", help="JSON file with the gate results (default: stdin)")
    args = parser.parse_args(argv)

    try:
        text = Path(args.input).read_text(encoding="utf-8") if args.input else sys.stdin.read()
        data = json.loads(text)
        validate(data)
        data, delta = narrow_to_delta(data)
    except (OSError, UnicodeDecodeError) as exc:
        print(f"pre-merge-verdict: cannot read input: {exc}", file=sys.stderr)
        return EXIT_INVALID
    except ValueError as exc:
        print(f"pre-merge-verdict: input is not valid JSON: {exc}", file=sys.stderr)
        return EXIT_INVALID
    except Invalid as exc:
        print(f"pre-merge-verdict: invalid input: {exc}", file=sys.stderr)
        return EXIT_INVALID

    result = evaluate(data)
    if delta is not None:
        result["delta"] = delta
    log_path = Path(os.environ.get(LOG_ENV) or DEFAULT_LOG)
    rows = log_rows(data, result["verdict"])
    result["log"] = {"path": str(log_path), "rows": len(rows), "written": write_log(log_path, rows)}
    print(json.dumps(result, indent=2))
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
