#!/usr/bin/env python3
"""
The decision card of an agent PR (#376): one PR comment that holds every
question the queue runner leaves for the human, and the "Waiting on you"
block of the loop's status message, both from the same card data.

Usage:
  queue-decision-card.py render  --input <file> [--human <file>] [--gates <file>]
                                 [--rework-limit-reached]
  queue-decision-card.py post    --repo <owner/name> --pr <N> --input <file>
                                 [--human <file>] [--gates <file>]
  queue-decision-card.py waiting --repo <owner/name> [--json]
  queue-decision-card.py handback --repo <owner/name>
  queue-decision-card.py rework-limit --repo <owner/name> --pr <N>
  queue-decision-card.py round   --repo <owner/name> --pr <N> --body-file <file>

Input (--input, one JSON object; an unknown key is an error):

  {
    "reason": "re-review BLOCKING",           # required: why a human is needed
    "review_url": "https://...",              # optional: the review the card is about
    "questions": [{"question": "...",         # optional: HUMAN decisions, left findings
                   "options": ["A: ...", "B: ..."], "recommendation": "A: ..."}],
    "blocking": ["..."],                      # optional: blocking reasons of the last review
    "rejected": ["<finding>: <reason>"],      # optional: findings the fix round rejected
    "scope": ["<finding>: <why unclear>"]     # optional: findings of unclear scope (#379)
  }

  "scope" holds findings the fix round could not place in or outside the
  PR's scope; each becomes a question with fixed options (A: fix it in this
  PR, recommended; B: a follow-up issue, out of this PR). A finding clearly
  out of scope is a follow-up issue (pr-followup.py) and never on the card.

  --human  a /pre-merge HUMAN decisions file (the same question objects as a
           JSON list); its questions come after those of --input
  --gates  a pre-merge-verdict.py input; its blocking_reasons (computed with
           that helper's rules, so MEDIUM/LOW findings never count) are added
           to "blocking". A "delta" in it narrows the findings first, as for
           the verdict (narrow_to_delta; git runs in the current directory)

Questions, in this order:
  1. the explicit questions (--input "questions", then one per "scope"
     finding, then --human);
  2. none, but blocking reasons and rejected findings: one derived question,
     the review against the fix round (A: rework round, B: merge as is;
     recommended A);
  3. none at all: "no decision needed; reply `go` to start a rework round".

The capped card (#510), on a PR that reached the rework limit (see
rework-limit below): no reply starts a round there, so the card offers none.
The explicit questions of --input and --human stay, as information for the
human's own decision; there is no scope question and no derived question (the
scope findings and the rejected findings are listed as plain lines instead),
and no `go`. Its answer line reads "Rework limit reached: merge, close or take over by hand; a reply starts no round."
and its data line carries "answer": "none". `post` detects the limit from the
PR comments it reads for the upsert; `render` builds it with
--rework-limit-reached. On a PR without a rework round both build the card
as above.

The card: its body starts with the line `<!-- queue-runner -->` (so rework
R3 and /refine never read it as review input) and then
`<!-- queue-runner:decisions -->`, which identifies the card. Numbered
questions, each with options lettered A, B, C (a leading "A: " of an input
option is replaced, not doubled), the recommended option marked, the
recommendation line, the blocking reasons, one line on how to answer, and a
data line for scripts:

  <!-- queue-runner:decisions-data {"version": 1, "answer": "choices|go|none",
       "questions": [{"n": 1, "options": ["A", "B"], "recommendation": "A"}]} -->

  "recommendation" is the letter the recommendation names (a leading letter
  such as "B" or "B: ...", or the full text of an option), else null.

Answer format, what the human replies on the PR:
  choices   one <number><letter> per question, separated by spaces: `1A 2C`
  go        the word `go` (the card has no question)
  none      no answer: the capped card; a reply is refused by `claim --rework`

render:  prints the card body; no gh call. --rework-limit-reached builds the
         capped card.
post:    upserts the card on the PR as the logged-in gh user (the account
         the loop comments with): the PR comments are read (paginated); the
         oldest comment whose body starts with both marker lines is edited;
         only when there is none is one created. A quoted card (lines
         starting with "> ") is not a card. Never creates a second card.
         Result on stdout:
           {"status": "created|updated", "card_url": "...", "comment_id": 1,
            "questions": 2, "answer": "choices|go|none", "duplicates": 0}
         "duplicates" counts further cards that were left alone.
waiting: the PRs that wait on the human: the open issues with both
         `needs-human` and `agent-pr`, mapped to the open PRs that close
         them, one row per PR with the question count of its card:

           Waiting on you (2 PRs):
           - PR #42 (issue #17): 2 questions, decision card <url>
           - PR #45 (issue #20): no decision needed, reply `go`, decision card <url>
           - PR #47 (issue #22): no decision card, <pr url>
           - PR #49 (issue #24): rework limit reached, decision card <url>

         (the last one a capped card, "answer": "none").
         Prints nothing when no PR waits. --json prints a list instead:
           [{"pr": 42, "pr_url": "...", "issues": [17], "questions": 2,
             "answer": "choices", "card_url": "..."}]
           ("questions", "answer" and "card_url" are null without a card)
handback: the open PRs the human handed back to the loop for a rework
         (#377), for `queue-claim.sh claim --rework`. A PR counts when it
         closes an open `agent-pr` issue without `agent-wip` or `epic`, and
           label  the PR has `agent-rework`, or
           reply  `needs-human` is on the PR or on such an issue, the PR has
                  a decision card, and a human replied after it: a PR
                  comment without the `<!-- queue-runner -->` marker and not
                  by a bot (the loop comments as the human's own gh user, so
                  the marker, not the author, tells them apart), created
                  after the cutoff. The cutoff is the card's last edit
                  (`updated_at`: each round edits the card), or the last
                  marker comment on the PR or on one of those issues when
                  that is later, so a reply the loop already answered (a
                  rework round, a failed or escalated release) never counts
                  twice. The last such reply is the answer.
         Prints a JSON list, [] when none:
           [{"pr": 42, "pr_url": "...", "issues": [17], "trigger": "label|reply",
             "reply_url": "...", "reply": "1A 2C", "answer_problem": null,
             "rework_limit_reached": false}]
         "reply_url" and "reply" are null for "label". "answer_problem" says
         why a reply is not in the card's answer format (the first non-empty
         line: `go`, or one known <number><letter> per question), else null;
         such a reply still hands the PR back, as a free-text answer. A reply
         to a capped card ("answer": "none") gets "the rework limit is
         reached; the card takes no answer".
         "rework_limit_reached" is the rework-limit answer for the PR:
         `claim --rework` refuses such a hand-back (#508).
rework-limit: prints `true` when the PR had its rework rounds, else `false`.
         A round counts by its round comment (`round` below, rework.md R4
         step 3): a PR comment whose first line is `<!-- queue-runner -->` and
         whose second is `## Queue runner: rework round`. Only a FIXED round
         posts one; an escalated or failed rework keeps its retry. The cap is
         REWORK_ROUND_LIMIT = 1 round per PR (#503 D4): `true` once the PR
         has that many round comments. `queue-claim.sh claim --rework` asks
         it for an issue-side `agent-rework`; it defines no limit of its own.
round:   posts the round comment of a FIXED rework round on the PR (#515):
         the marker line, the round heading, a blank line, then the text of
         --body-file (the part below the heading). The same constants write
         the two lines that rework-limit reads, so the cap cannot drift off.
         A body that is empty or already starts with the marker is a usage
         error. Result on stdout:
           {"status": "created", "comment_url": "...", "comment_id": 1}

A gh failure prints {"status": "failed", "stage":
"comments|create|update|issues|prs", "error": "..."} on stdout.

Exit codes:
  0  rendered, posted, listed, the rework limit printed, or the round
     comment posted
  2  usage error or invalid input; nothing was sent, stderr says why
  3  a gh or GitHub error; see the JSON result
"""

import argparse
import importlib.util
import json
import re
import subprocess
import sys
import tempfile
from collections import namedtuple
from pathlib import Path

BIN_DIR = Path(__file__).resolve().parent
POST_SCRIPT = BIN_DIR / "pre-merge-post.py"

# The marker every queue-runner comment starts with (pr-review-threads.py,
# queue-claim.sh, rework.md R3); the card marker on the next line names the card.
MARKER = "<!-- queue-runner -->"
CARD_MARKER = "<!-- queue-runner:decisions -->"
CARD_HEAD = f"{MARKER}\n{CARD_MARKER}"
DATA_PREFIX = "<!-- queue-runner:decisions-data "
DATA_SUFFIX = " -->"
DATA_VERSION = 1

ANSWER_CHOICES = "choices"
ANSWER_GO = "go"
# A card on a PR that reached REWORK_ROUND_LIMIT (#510): it takes no answer.
ANSWER_NONE = "none"
INPUT_KEYS = ("reason", "review_url", "questions", "blocking", "rejected", "scope")

PR_LABEL = "agent-pr"
REWORK_LABEL = "agent-rework"
# A closing issue with one of these is not handed back: a round runs (#377).
HANDBACK_SKIP_LABELS = {"agent-wip", "epic"}
TRIGGER_LABEL = "label"
TRIGGER_REPLY = "reply"
# The round comment of a FIXED rework round (rework.md R4 step 3, posted by
# `round`, #515): the marker line, then this heading. An escalated or failed
# round posts none (#300 D5).
ROUND_HEADING = "## Queue runner: rework round"
# Rework rounds per PR (#503 D4, #508): `claim --rework` refuses a hand-back
# of a PR with this many round comments.
REWORK_ROUND_LIMIT = 1
BOT_USER_TYPE = "Bot"
# One answer of a `choices` card: question number and option letter, "2C".
ANSWER_TOKEN = re.compile(r"^(\d+)([A-Za-z])$")
GH_FETCH_LIMIT = 200
PAGE_SIZE = 100
ERROR_LINES = 5
LETTERS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
# "A: text", "B. text", "C) text": a letter the input already put in front.
LETTER_PREFIX = re.compile(r"^([A-Z])\s*[:.)]\s*")
# A recommendation that names an option: "B", "B: ...", "B, because ...".
RECOMMENDED_LETTER = re.compile(r"^\s*([A-Z])\s*(?:$|[:.),])")

STATUS_CREATED = "created"
STATUS_UPDATED = "updated"
STATUS_FAILED = "failed"
STAGE_COMMENTS = "comments"
STAGE_CREATE = "create"
STAGE_UPDATE = "update"
STAGE_ISSUES = "issues"
STAGE_PRS = "prs"

EXIT_OK = 0
EXIT_USAGE = 2
EXIT_FAILED = 3

DERIVED_QUESTION = ("The fix round rejected findings that the review still blocks on. "
                    "Which side holds?")
DERIVED_OPTIONS = ["The review: a rework round fixes the blocking findings",
                   "The fix round: the findings do not hold; the PR can be merged as it is"]
DERIVED_RECOMMENDATION = "A: the review is the independent check"
GO_TEXT = "no decision needed; reply `go` to start a rework round"
# A finding of unclear scope (#379): in this PR, or a follow-up issue.
SCOPE_QUESTION = "Is this finding in the scope of this PR? {finding}"
SCOPE_OPTIONS = ["Fix it in this PR: a rework round addresses it",
                 "Out of scope: the next round files a follow-up issue and leaves it out of this PR"]
SCOPE_RECOMMENDATION = "A: the review raised it on this PR, and its scope is not clearly elsewhere"
# The capped card (#510): what replaces the derived questions and the answer line.
LIMIT_TEXT = "Rework limit reached: merge, close or take over by hand; a reply starts no round"
LIMIT_SCOPE_TITLE = "Scope unclear (no question after the rework limit):"
REJECTED_TITLE = "Rejected by the fix round:"
LIMIT_ANSWER_PROBLEM = "the rework limit is reached; the card takes no answer"


def scope_question(finding):
    return {"question": SCOPE_QUESTION.format(finding=finding), "options": SCOPE_OPTIONS,
            "recommendation": SCOPE_RECOMMENDATION}


def _load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


P = _load_module("pre_merge_post", POST_SCRIPT)
V = P.V
Invalid = V.Invalid


class CardFailed(Exception):
    def __init__(self, stage, error):
        super().__init__(error)
        self.stage, self.error = stage, error


# --- input --------------------------------------------------------------------------

def _strings(data, key):
    value = data.get(key, [])
    if not isinstance(value, list) or not all(isinstance(v, str) and v.strip() for v in value):
        raise Invalid(f"'{key}' must be a list of non-empty strings")
    return [v.strip() for v in value]


CardInput = namedtuple("CardInput", "reason review_url questions scope human blocking rejected")


def load_input(path, human_path=None, gates_path=None):
    """The validated card input; the questions of --input, "scope" and --human apart."""
    data = P.load_json(path, "--input file")
    if not isinstance(data, dict):
        raise Invalid("--input must be a JSON object")
    unknown = sorted(set(data) - set(INPUT_KEYS))
    if unknown:
        raise Invalid(f"--input: unknown key(s): {', '.join(unknown)}")
    reason = data.get("reason")
    if not isinstance(reason, str) or not reason.strip():
        raise Invalid("--input: 'reason' is required")
    review_url = data.get("review_url") or ""
    if not isinstance(review_url, str):
        raise Invalid("--input: 'review_url' must be a string")
    questions = data.get("questions", [])
    if questions:
        P.validate_human(questions)
    scope = _strings(data, "scope")
    human = []
    if human_path:
        human = P.load_json(human_path, "--human file")
        P.validate_human(human)
    blocking = _strings(data, "blocking")
    if gates_path:
        gates = P.load_json(gates_path, "--gates file")
        V.validate(gates)
        # A delta review's gates are narrowed first, as pre-merge-post.py does (#515).
        gates, _ = V.narrow_to_delta(gates)
        blocking += [r for r in V.evaluate(gates)["blocking_reasons"] if r not in blocking]
    return CardInput(reason.strip(), review_url.strip(), questions, scope, human, blocking,
                     _strings(data, "rejected"))


# --- card ---------------------------------------------------------------------------

def option_text(option):
    return LETTER_PREFIX.sub("", option.strip(), count=1)


def recommended_letter(recommendation, texts):
    """The letter of the option the recommendation names, or None."""
    letters = LETTERS[:len(texts)]
    match = RECOMMENDED_LETTER.match(recommendation)
    if match and match.group(1) in letters:
        return match.group(1)
    wanted = option_text(recommendation).casefold()
    for letter, text in zip(letters, texts):
        if text.casefold() == wanted:
            return letter
    return None


def card_questions(card, capped):
    """The numbered questions of the card; derived ones per the rules of --help.

    A capped card (the PR reached REWORK_ROUND_LIMIT) has no derived question:
    neither the scope questions nor the review against the fix round."""
    if capped:
        questions = [*card.questions, *card.human]
    else:
        questions = [*card.questions, *(scope_question(f) for f in card.scope), *card.human]
    if not capped and not questions and card.blocking and card.rejected:
        questions = [{"question": DERIVED_QUESTION, "options": DERIVED_OPTIONS,
                      "recommendation": DERIVED_RECOMMENDATION,
                      "details": (REJECTED_TITLE, card.rejected)}]
    out = []
    for n, q in enumerate(questions, 1):
        texts = [option_text(o) for o in q["options"]]
        if len(texts) > len(LETTERS):
            raise Invalid(f"question {n}: at most {len(LETTERS)} options")
        out.append({"n": n, "question": q["question"].strip(), "texts": texts,
                    "recommendation": q["recommendation"].strip(),
                    "letter": recommended_letter(q["recommendation"], texts),
                    "details": q.get("details")})
    return out


def card_data(numbered, capped):
    answer = ANSWER_NONE if capped else ANSWER_CHOICES if numbered else ANSWER_GO
    return {"version": DATA_VERSION, "answer": answer,
            "questions": [{"n": q["n"], "options": list(LETTERS[:len(q["texts"])]),
                           "recommendation": q["letter"]} for q in numbered]}


def render(card, numbered, capped):
    why = f"Why a human is needed: {card.reason}."
    if card.review_url:
        why += f" Review: {card.review_url}"
    parts = [CARD_HEAD, "## Queue runner: decision card", "", why, ""]
    for q in numbered:
        parts += [f"### {q['n']}. {q['question']}", ""]
        if q["details"]:
            title, items = q["details"]
            parts += [title, P.bullet_list(items), ""]
        for letter, text in zip(LETTERS, q["texts"]):
            mark = " (recommended)" if letter == q["letter"] else ""
            parts.append(f"- **{letter}**: {text}{mark}")
        parts += ["", f"Recommendation: {q['recommendation']}", ""]
    if capped:
        # The findings of the dropped derived questions stay on the card as lines.
        for title, items in ((LIMIT_SCOPE_TITLE, card.scope), (REJECTED_TITLE, card.rejected)):
            if items:
                parts += [title, P.bullet_list(items), ""]
    if card.blocking:
        parts += ["Still blocking:", P.bullet_list(card.blocking), ""]
    if capped:
        parts.append(f"**How to answer:** {LIMIT_TEXT}.")
    elif numbered:
        example = " ".join(f"{q['n']}{q['letter'] or LETTERS[0]}" for q in numbered)
        parts.append("**How to answer:** reply on this PR with the number and letter of your "
                     f"choice per question, e.g. `{example}`.")
    else:
        parts.append(f"**How to answer:** {GO_TEXT}.")
    parts += ["", f"{DATA_PREFIX}{json.dumps(card_data(numbered, capped))}{DATA_SUFFIX}"]
    return "\n".join(parts) + "\n"


def build(card, capped):
    """The card body and its data; <capped> when the PR reached the rework limit."""
    numbered = card_questions(card, capped)
    return render(card, numbered, capped), card_data(numbered, capped)


def is_card(body):
    return (body or "").replace("\r\n", "\n").startswith(CARD_HEAD)


def read_data(body):
    """The data line of a card, or None when it is missing or unreadable."""
    for line in (body or "").splitlines():
        line = line.strip()
        if line.startswith(DATA_PREFIX) and line.endswith(DATA_SUFFIX):
            try:
                data = json.loads(line[len(DATA_PREFIX):-len(DATA_SUFFIX)])
            except ValueError:
                return None
            return data if isinstance(data, dict) else None
    return None


# --- gh -----------------------------------------------------------------------------

def gh(stage, *args, payload=None):
    """Run `gh <args>` as the logged-in user; returns stdout or raises CardFailed."""
    with tempfile.TemporaryDirectory(prefix="queue-decision-card.") as work:
        cmd = ["gh", *args]
        if payload is not None:
            body = Path(work) / "request.json"
            body.write_text(json.dumps(payload), encoding="utf-8")
            cmd += ["--input", str(body)]
        try:
            r = subprocess.run(cmd, capture_output=True, text=True)
        except OSError as exc:
            raise CardFailed(stage, f"cannot run gh: {exc}")
    if r.returncode != 0:
        lines = [l for l in r.stderr.splitlines() if l.strip()]
        raise CardFailed(stage, " | ".join(lines[-ERROR_LINES:]) or f"exit {r.returncode}, no message")
    return r.stdout


def gh_json(stage, *args):
    try:
        return P.parse_pages(gh(stage, *args))
    except ValueError as exc:
        raise CardFailed(stage, f"unreadable answer: {exc}")


def pr_comments(repo, pr):
    return gh_json(STAGE_COMMENTS, "api", "--paginate",
                   f"repos/{repo}/issues/{pr}/comments?per_page={PAGE_SIZE}")


def answer_json(stage, text):
    try:
        return json.loads(text)
    except ValueError as exc:
        raise CardFailed(stage, f"unreadable answer: {exc}")


def upsert(repo, pr, comments, body, data):
    """Edit the oldest card among the PR's <comments>, or create one."""
    found = [c for c in comments if is_card(c.get("body"))]
    found.sort(key=lambda c: c.get("id") or 0)
    if found:
        card = answer_json(STAGE_UPDATE, gh(STAGE_UPDATE, "api", "-X", "PATCH",
                                            f"repos/{repo}/issues/comments/{found[0]['id']}",
                                            payload={"body": body}))
        status = STATUS_UPDATED
    else:
        card = answer_json(STAGE_CREATE, gh(STAGE_CREATE, "api", "-X", "POST",
                                            f"repos/{repo}/issues/{pr}/comments",
                                            payload={"body": body}))
        status = STATUS_CREATED
    return {"status": status, "card_url": card.get("html_url", ""), "comment_id": card.get("id"),
            "questions": len(data["questions"]), "answer": data["answer"],
            "duplicates": max(len(found) - 1, 0)}


def waiting_rows(repo):
    """One row per open PR that closes an issue waiting on the human."""
    issues = gh_json(STAGE_ISSUES, "api", "--paginate",
                     f"repos/{repo}/issues?state=open&labels={V.HUMAN_LABEL},{PR_LABEL}"
                     f"&per_page={PAGE_SIZE}")
    waiting = {i["number"] for i in issues if "pull_request" not in i}
    if not waiting:
        return []
    prs = answer_json(STAGE_PRS, gh(STAGE_PRS, "pr", "list", "--repo", repo, "--state", "open",
                                    "--limit", str(GH_FETCH_LIMIT),
                                    "--json", "number,url,closingIssuesReferences"))
    rows = []
    for pr in sorted(prs, key=lambda p: p["number"]):
        closes = sorted(i["number"] for i in pr.get("closingIssuesReferences") or []
                        if i.get("number") in waiting)
        if not closes:
            continue
        cards = sorted((c for c in pr_comments(repo, pr["number"]) if is_card(c.get("body"))),
                       key=lambda c: c.get("id") or 0)
        row = {"pr": pr["number"], "pr_url": pr.get("url", ""), "issues": closes,
               "questions": None, "answer": None, "card_url": None}
        if cards:
            data = read_data(cards[0].get("body")) or {}
            questions = data.get("questions")
            row.update(card_url=cards[0].get("html_url", ""), answer=data.get("answer"),
                       questions=len(questions) if isinstance(questions, list) else None)
        rows.append(row)
    return rows


def plural(count, word):
    return f"{count} {word}{'' if count == 1 else 's'}"


def waiting_text(rows):
    if not rows:
        return ""
    lines = [f"Waiting on you ({plural(len(rows), 'PR')}):"]
    for row in rows:
        issues = ", ".join(f"#{n}" for n in row["issues"])
        head = f"- PR #{row['pr']} ({'issue' if len(row['issues']) == 1 else 'issues'} {issues}): "
        if row["card_url"] is None:
            lines.append(f"{head}no decision card, {row['pr_url']}")
        elif row["answer"] == ANSWER_NONE:
            lines.append(f"{head}rework limit reached, decision card {row['card_url']}")
        elif row["answer"] == ANSWER_GO:
            lines.append(f"{head}no decision needed, reply `go`, decision card {row['card_url']}")
        elif row["questions"] is not None:
            lines.append(f"{head}{plural(row['questions'], 'question')}, "
                         f"decision card {row['card_url']}")
        else:
            lines.append(f"{head}questions unknown, decision card {row['card_url']}")
    return "\n".join(lines) + "\n"


# --- handback -----------------------------------------------------------------------

def label_names(item):
    return {label.get("name") for label in item.get("labels") or []}


def is_marked(body):
    return (body or "").replace("\r\n", "\n").startswith(MARKER)


def last_marked(comments):
    """Creation time of the last queue-runner comment, or ""."""
    return max((c.get("created_at") or "" for c in comments if is_marked(c.get("body"))), default="")


def is_round(body):
    """A rework round comment: the marker line, then the round heading."""
    lines = (body or "").replace("\r\n", "\n").split("\n")
    return len(lines) > 1 and lines[0] == MARKER and lines[1].rstrip() == ROUND_HEADING


def rework_limit_reached(comments):
    """The PR's comments hold REWORK_ROUND_LIMIT rework round comments or more."""
    return sum(1 for c in comments if is_round(c.get("body"))) >= REWORK_ROUND_LIMIT


def round_body(path):
    """The round comment for the body in <path>: the marker line and the round
    heading that is_round reads, then the body (#515 D4)."""
    try:
        text = Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise Invalid(f"cannot read --body-file: {exc}")
    text = text.lstrip("\n")
    if not text.strip():
        raise Invalid("--body-file is empty")
    if text.lstrip().startswith(MARKER):
        raise Invalid(f"--body-file starts with {MARKER}: the round command writes it and the heading")
    return f"{MARKER}\n{ROUND_HEADING}\n\n{text}"


def post_round(repo, pr, body):
    """Post the round comment on the PR."""
    posted = answer_json(STAGE_CREATE, gh(STAGE_CREATE, "api", "-X", "POST",
                                          f"repos/{repo}/issues/{pr}/comments",
                                          payload={"body": body}))
    return {"status": STATUS_CREATED, "comment_url": posted.get("html_url", ""),
            "comment_id": posted.get("id")}


def answer_problem(text, data):
    """Why a reply is not in the card's answer format, or None when it is.

    The first non-empty line counts, without surrounding backticks."""
    line = next((l.strip().strip("`").strip() for l in (text or "").splitlines() if l.strip()), "")
    if not isinstance(data, dict):
        return "the card has no readable data line"
    if data.get("answer") == ANSWER_NONE:
        return LIMIT_ANSWER_PROBLEM
    if data.get("answer") == ANSWER_GO:
        return None if line.casefold() == ANSWER_GO else f"not `{ANSWER_GO}`"
    options = {q.get("n"): q.get("options") or [] for q in data.get("questions") or []
               if isinstance(q, dict)}
    seen = set()
    for token in line.split():
        match = ANSWER_TOKEN.match(token)
        if not match:
            return f"'{token}' is not <number><letter>"
        n, letter = int(match.group(1)), match.group(2).upper()
        if n not in options:
            return f"no question {n}"
        if letter not in options[n]:
            return f"question {n} has no option {letter}"
        if n in seen:
            return f"question {n} answered twice"
        seen.add(n)
    missing = sorted(set(options) - seen)
    if missing:
        return "no answer to question " + ", ".join(str(n) for n in missing)
    return None


def human_reply(repo, comments, issues):
    """The last human reply to the PR's decision card, with the card's data.

    <comments> are the PR's comments. A reply is a PR comment without the
    queue-runner marker, not by a bot, created after the cutoff: the card's
    last edit, or the last queue-runner comment on the PR or on one of the
    issues when that is later."""
    cards = sorted((c for c in comments if is_card(c.get("body"))), key=lambda c: c.get("id") or 0)
    if not cards:
        return None
    card = cards[0]
    cutoff = max(card.get("updated_at") or card.get("created_at") or "", last_marked(comments))

    def replies(after):
        return [c for c in comments if not is_marked(c.get("body"))
                and (c.get("user") or {}).get("type") != BOT_USER_TYPE
                and (c.get("created_at") or "") > after]

    if not replies(cutoff):
        return None
    cutoff = max([cutoff, *(last_marked(pr_comments(repo, n)) for n in issues)])
    found = replies(cutoff)
    if not found:
        return None
    return max(found, key=lambda c: (c.get("created_at") or "", c.get("id") or 0)), read_data(card.get("body"))


def handback_rows(repo):
    """One row per open PR the human handed back to the loop for a rework."""
    issues = gh_json(STAGE_ISSUES, "api", "--paginate",
                     f"repos/{repo}/issues?state=open&labels={PR_LABEL}&per_page={PAGE_SIZE}")
    agent_issues = {i["number"]: label_names(i) for i in issues
                    if "pull_request" not in i and not label_names(i) & HANDBACK_SKIP_LABELS}
    if not agent_issues:
        return []
    prs = answer_json(STAGE_PRS, gh(STAGE_PRS, "pr", "list", "--repo", repo, "--state", "open",
                                    "--limit", str(GH_FETCH_LIMIT),
                                    "--json", "number,url,labels,closingIssuesReferences"))
    rows = []
    for pr in sorted(prs, key=lambda p: p["number"]):
        closes = sorted(i["number"] for i in pr.get("closingIssuesReferences") or []
                        if i.get("number") in agent_issues)
        if not closes:
            continue
        row = {"pr": pr["number"], "pr_url": pr.get("url", ""), "issues": closes,
               "trigger": None, "reply_url": None, "reply": None, "answer_problem": None,
               "rework_limit_reached": False}
        pr_labels = label_names(pr)
        waits = V.HUMAN_LABEL in pr_labels or any(V.HUMAN_LABEL in agent_issues[n] for n in closes)
        if REWORK_LABEL not in pr_labels and not waits:
            continue
        comments = pr_comments(repo, pr["number"])
        if REWORK_LABEL in pr_labels:
            row["trigger"] = TRIGGER_LABEL
        else:
            found = human_reply(repo, comments, closes)
            if found:
                reply, data = found
                row.update(trigger=TRIGGER_REPLY, reply_url=reply.get("html_url", ""),
                           reply=reply.get("body") or "",
                           answer_problem=answer_problem(reply.get("body"), data))
        if row["trigger"]:
            row["rework_limit_reached"] = rework_limit_reached(comments)
            rows.append(row)
    return rows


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


def add_input_args(p):
    p.add_argument("--input", required=True, help="the card input (JSON)")
    p.add_argument("--human", help="a /pre-merge HUMAN decisions file")
    p.add_argument("--gates", help="a pre-merge-verdict.py input; adds its blocking reasons")


def main(argv=None):
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    p_render = sub.add_parser("render", help="print the card body")
    add_input_args(p_render)
    p_render.add_argument("--rework-limit-reached", action="store_true",
                          help="the capped card of a PR that had its rework rounds")
    p_post = sub.add_parser("post", help="create or update the PR's decision card")
    p_post.add_argument("--repo", required=True, type=repo_arg)
    p_post.add_argument("--pr", required=True, type=pr_arg)
    add_input_args(p_post)
    p_wait = sub.add_parser("waiting", help="the 'Waiting on you' block")
    p_wait.add_argument("--repo", required=True, type=repo_arg)
    p_wait.add_argument("--json", action="store_true")
    p_back = sub.add_parser("handback", help="the PRs the human handed back for a rework (JSON)")
    p_back.add_argument("--repo", required=True, type=repo_arg)
    p_limit = sub.add_parser("rework-limit", help="true when the PR had its rework rounds")
    p_limit.add_argument("--repo", required=True, type=repo_arg)
    p_limit.add_argument("--pr", required=True, type=pr_arg)
    p_round = sub.add_parser("round", help="post the round comment of a FIXED rework round")
    p_round.add_argument("--repo", required=True, type=repo_arg)
    p_round.add_argument("--pr", required=True, type=pr_arg)
    p_round.add_argument("--body-file", required=True,
                         help="the comment text below the round heading")
    args = parser.parse_args(argv)

    try:
        if args.command == "round":
            result = post_round(args.repo, args.pr, round_body(args.body_file))
            print(json.dumps(result, indent=2))
            return EXIT_OK
        if args.command == "rework-limit":
            print(json.dumps(rework_limit_reached(pr_comments(args.repo, args.pr))))
            return EXIT_OK
        if args.command == "handback":
            print(json.dumps(handback_rows(args.repo), indent=2))
            return EXIT_OK
        if args.command == "waiting":
            rows = waiting_rows(args.repo)
            sys.stdout.write(json.dumps(rows, indent=2) + "\n" if args.json else waiting_text(rows))
            return EXIT_OK
        card = load_input(args.input, args.human, args.gates)
        if args.command == "render":
            body, _ = build(card, args.rework_limit_reached)
            sys.stdout.write(body)
            return EXIT_OK
        comments = pr_comments(args.repo, args.pr)
        body, data = build(card, rework_limit_reached(comments))
        result = upsert(args.repo, args.pr, comments, body, data)
    except Invalid as exc:
        print(f"queue-decision-card: invalid input: {exc}", file=sys.stderr)
        return EXIT_USAGE
    except CardFailed as exc:
        print(json.dumps({"status": STATUS_FAILED, "stage": exc.stage, "error": exc.error}, indent=2))
        return EXIT_FAILED
    print(json.dumps(result, indent=2))
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
