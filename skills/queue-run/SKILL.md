---
name: queue-run
description: One iteration of the local queue runner - claim the highest-priority agent-ready issue, refine and implement it in a sub-agent, release it. Driven by /loop
argument-hint: "[--budget N] [--max-prs N] [--max-idle N] [--model <model>]"
user-invocable: true
---

# Queue Run

One iteration of the local queue runner (#183). It takes one `agent-ready` issue
through `/refine <N> auto` and `/implement <N>` to an open PR, without a human,
unless the issue hits the escalation list. Repeat it with `/loop`, self-paced:

```
/loop /queue-run
/loop /queue-run --budget 5 --max-prs 4 --model sonnet
```

The labels and the escalation categories are described in
`<toolkit-root>/docs/escalation-list.md` (the single source), where
`<toolkit-root>` is what `~/.claude/bin/toolkit-root.sh` prints: the
skill runs in a project repo, where a bare `docs/` path does not resolve. This
skill only detects an escalation; `/refine` and the escalation hook raise it.

## Arguments

`/loop` passes the same arguments to every iteration.

| Argument | Default | Meaning |
|---|---|---|
| `--budget N` | 10 | Releases (pr, rework, escalated, failed) this loop may make; then it stops. Idle iterations do not count (#251, D1, D3) |
| `--max-prs N` | 3 | Agent PR WIP limit, passed to `agent-pr-wip.sh --limit` (D6). A separate brake: review backlog, not tokens |
| `--max-idle N` | 16 | Consecutive idle iterations (8 hours at 30 minutes) before the loop stops (D4, D5) |
| `--model <model>` | the session's | Model of the sub-agents of Steps 4 and 4c (D3) |

A value that is not a positive integer (or, for `--model`, empty) or an
unknown argument: claim nothing, stop the loop (see "Pacing") and report the
usage.

`<budget>`, `<max-prs>`, `<max-idle>` and `<model>` below are these values.

## Limits

The two limits of the review rounds (#503 D3, #507 D2). They are defined
here and nowhere else: `references/review-and-fix.md`, `references/rework.md`
and `<toolkit-root>/docs/escalation-list.md` name them and repeat no value.

| Name | Value | Meaning |
|---|---|---|
| `THREAD_BUDGET` | 10 | MEDIUM/LOW review-app threads of one PR that get a fix attempt, MEDIUM before LOW. Every one past it becomes a follow-up issue without a fix attempt |
| `HIGH_THRESHOLD` | 5 | Entries of `blocking_reasons` in a review's verdict (a `tests: N failed` and each `AC NOT MET` count as one) from which a `BLOCKING` first review gets no fix round: it is released with `needs-human` and a decision card |

A sub-agent prompt gets `THREAD_BUDGET` as its `<thread-budget>` placeholder;
the loop session applies `HIGH_THRESHOLD` itself (Step 4c).

## Preconditions

Check these before starting a loop. They are not checked by the skill itself.

- **One runner at a time.** Claiming is two label calls, not an atomic lock.
  `queue-claim.sh` re-reads the labels before and after a claim and backs off
  when they changed, but two runners can still both claim the same issue in
  the same second.
- **Auto mode.** A permission prompt in an unattended session hangs it until
  someone looks. Run the loop in auto mode (or with an allowlist that covers
  `gh`, `git -C`, the `~/.claude/bin/` scripts and the project's test runner).
- **Toolkit work in a worktree (#158).** Every issue is implemented in a linked
  worktree, never in the checkout the session started in. In the toolkit repo
  the checkout `~/.claude/bin` points into is live in every session; it stays on
  `main` for the whole run. Step 6 checks it.
- **Start the loop from the repository's main checkout**, on its default
  branch. That checkout is `<repo>` below; it is only read, never written.

## One iteration

The session running the loop stays thin: it calls a few scripts, spawns the
sub-agents (the issue sub-agent, and on a PR a reviewer and at most one fix
round), measures their tokens and releases the claim. All issue work happens
in the sub-agents.

`<project>` is the basename of `<repo>`, lowercase, non-alphanumerics as `-`.

### Step 0: Gate

```bash
~/.claude/bin/queue-budget.sh gate <budget>
```

It checks, between issues only, the four conditions that end the loop:

- the stop file `~/.claude/queue-stop` exists. Create it (`touch`) to stop a
  running loop after its current issue. The loop never deletes it: remove it
  yourself before starting a new loop (D7);
- `CLAUDE_CODE_SESSION_ID` is missing: the budget cannot be counted, so the
  loop fails closed (D8);
- this session's releases in `~/.claude/queue-runs.tsv` reached `<budget>`;
- `<toolkit-root>/docs/escalation-list.md` is not readable (#440, D1). The
  cause is machine-wide, so the loop stops before a claim instead of
  failing every issue it would claim.

The first gate that lets the loop go on records the loop start; "Stop the
loop" measures this session's own tokens from there (#270).

- exit 0: prints `budget <used>/<budget>`; note `<used>` for Step 7, continue.
- exit 1: claim nothing, stop the loop (see "Pacing") and report the printed
  line.

### Step 1: Rework, then capacity

Note the current branch of `<repo>` for Step 6:
`git -C <repo> branch --show-current`.

Rework comes first, without a WIP check: it finishes an open agent PR instead
of adding one (#300, D4).

```bash
~/.claude/bin/queue-claim.sh --repo <repo> claim --rework
```

It prints `<N>` of the highest-priority `agent-rework` issue (oldest first
within a priority), or nothing. A PR the human handed back on the PR itself
(a reply to its decision card, or `agent-rework` on the PR) is moved onto
its issue first, one line on stderr per PR; a warning there (a reply not in
the card's answer format) goes into the Step 7 line. The claim puts the
issue's open PR back to draft with `queue:working` (#470). A number:
follow `~/.claude/skills/queue-run/references/rework.md` (Read it now)
instead of Steps 2 to 5, then Steps 6 and 7. Exit 1: as for Step 2.
Nothing: check capacity.

```bash
~/.claude/bin/agent-pr-wip.sh --repo <repo> --limit <max-prs>
```

- exit 0: below the agent PR WIP limit, continue.
- exit 1: the limit is reached. Claim nothing; go to "Pacing" (idle).
- exit 2: the count is unknown. Treat it as exit 1 and report the stderr.

### Step 2: Claim

```bash
~/.claude/bin/queue-claim.sh --repo <repo> claim
```

It prints the claimed issue number `<N>`, or nothing when the queue is empty.
The highest `priority:*` label goes first, the oldest first within one
priority. Epics, issues with `needs-human` and issues already claimed are
never claimed; neither is an issue without a priority label, which gets
`needs-triage` instead (a line on stderr per issue). Empty output: go to "Pacing" (idle). Exit 1: `gh` failed; nothing
was claimed or the claim may be half-set; report the stderr and stop the loop
(see "Pacing").

### Step 3: Fetch the issue

```bash
~/.claude/bin/gh-save.sh /tmp/<project>-queue-issue-<N>.json issue view <N> --json title,body,labels
```

Read it for the title. Pick `<slug>`: a short kebab-case summary of the title.

### Step 4: Spawn the issue sub-agent

Use the Agent tool, `subagent_type: "general-purpose"`, and with `--model`
also `model: "<model>"`; without it, pass no `model` (the session's model). It runs in the
background; the launch result holds its `agentId: <id>` (note it for Step 4b),
and its completion notification is the wake signal for Step 4b. Until that
notification arrives, release nothing, claim nothing and do not end the
iteration: `agent-wip` stays on until the outcome exists (see "Pacing" for the
fallback wakeup). The spike on #188 confirmed that this sub-agent can run
`/implement` including its own Phase 3 verification sub-agent.

The report arrives in the completion notification. A sub-agent that ends
without a report holding one of the three result blocks below is a failure.

Prompt, with the placeholders filled in. `<toolkit-root>` is not a
placeholder: leave it as written; the prompt defines it and the sub-agent
resolves it.

```
You work GitHub issue #<N> (<title>) for the unattended queue runner in
<repo>. There is no human in this session: never wait for an answer or a
confirmation, and never ask one.

## Worktree: read before running anything

Your working directory resets between every Bash call, and exported variables
do not survive. <repo> is the checkout the runner started in: never modify it,
never run git checkout/switch/commit in it. All work happens in a linked
worktree, <worktree> below:

1. Run `env -C <repo> ~/.claude/bin/git-resolve-worktree.sh --issue <N> --create <slug>`.
   - In the toolkit repo this prints the sibling worktree `<repo>-<N>` (created
     or reused). That is <worktree>.
   - Elsewhere it prints a path. If that path is <repo> itself, there is no
     linked worktree yet: create one with
     `git -C <repo> fetch origin` and
     `git -C <repo> worktree add --no-track -b issue-<N>-<slug> <repo>-<N> origin/<default-branch>`
     (`<default-branch>` from `~/.claude/bin/git-find-base-branch --repo <repo>`);
     <worktree> is `<repo>-<N>`. If `<repo>-<N>` already exists as a worktree
     of this repo (a retry), reuse it.
2. Use `git -C <worktree> ...`, `~/.claude/bin/git-commit.sh --repo <worktree> ...`,
   and absolute paths under <worktree> for Read/Edit/Write/Glob/Grep.

## Step A: refine

Invoke the Skill tool with skill "refine" and args "<N> auto", and follow it.
Its issue-branch step finds <worktree> on issue-<N>-* and reuses it: it never
creates a second branch or touches <repo>. It ends with `/retro <N> auto`,
which commits its project docs on that branch (no PR yet, so no push).

Then read the labels:
`~/.claude/bin/gh-save.sh /tmp/<project>-queue-labels-<N>.json issue view <N> --json labels`.
If they include `needs-human`, or refine ended with `Escalated:` or `Waiting:`,
stop here and report ESCALATED. If refine ended with `Stopped:` (it could not
read the escalation list), stop here and report FAILED with that line as the
error. Do not start Step B.

## Step B: implement

Invoke the Skill tool with skill "implement" and args "<N> <worktree>", and
follow it. Phase 4 opens the PR with `--no-merge`: never merge anything.
Right after Phase 4 prints the PR URL, before anything else, make the PR a
draft that says the loop is still at work:
`~/.claude/bin/queue-claim.sh --repo <worktree> pr-state <url> working`.
A non-zero exit does not stop you: note its stderr and go on (the runner
repeats the call).
This run is unattended, so its Phase 6 is `/retro <N> auto`: it pushes its
`retro:` commit to the PR branch and rewrites the PR body's `## Retro`
section. It never creates a toolkit issue or a `retro-*` PR.

Escalation during implement:
- The categories are in `<toolkit-root>/docs/escalation-list.md`, where
  `<toolkit-root>` is what `~/.claude/bin/toolkit-root.sh` prints
  (a bare `docs/` path resolves against the project, not the toolkit). Read
  it before the first decision; when it cannot be read, decide nothing, stop
  and report FAILED with `ERROR: escalation list unreadable at <path>`.
- If a decision falls in one of those categories, or would
  change scope or an active `(HIL)` decision of the issue: do not decide it.
  Post one comment on #<N> with the question, the options and your
  recommendation, add the label (`gh issue edit <N> --add-label needs-human`),
  stop and report ESCALATED.
- If hook-escalation-check.sh BLOCKS opening the PR: that is an escalation,
  not a failure. Follow the hook's message (comment with question, options and
  recommendation, add `needs-human`), never work around it, and report
  ESCALATED.

## Response format

Hand back exactly one of:

PR_OPENED:
PR_URL: <url>
WORKTREE: <worktree>

ESCALATED:
REASON: <question and category, or the hook's block>
COMMENT_URL: <url of the comment holding the question, if known>

FAILED:
ERROR: <what went wrong>
ATTEMPTS: <what was tried>
LAST_ERROR_OUTPUT: <relevant output>
WORKTREE: <worktree, if one was made>
```

### Step 4b: Measure the tokens

`<id>` is the issue sub-agent's `agentId` from the launch result of Step 4.
Measure that agent and every agent it spawned, whatever the outcome (a
failed or escalated run costs just as much):

```bash
~/.claude/bin/cmd-save.sh /tmp/<project>-queue-tokens-<N>-issue.json ~/.claude/bin/agent-tokens.py --agent <id> --json
```

- exit 0: the issue part is measured.
- exit 1 (no transcript), exit 2 (ambiguous or unreadable), or no `agentId` in
  the launch result: the measurement failed. That never fails the iteration;
  the whole-issue total is then unknown (Step 5).

Step 4c measures each sub-agent it spawns the same way, one file per agent:
`-review-1`, `-review-2` and `-fix` instead of `-issue`. Only files measured in
this iteration count; a file left from an earlier run of the issue does not.

The `subagent_tokens` of a completion notice is not this number: it is roughly
the final context size.

### Step 4c: Review the PR

Only when the report is `PR_OPENED`, `gh-save.sh /tmp/<project>-queue-pr-<N>.json pr view <url> --json number,state`
reads `OPEN`, and the labels (read as in Step 5) do not include
`needs-human`. Otherwise go to Step 5.

First put the PR in the state `working` (draft + `queue:working`, #470), the
backstop for the issue sub-agent's own call; it is idempotent:
`~/.claude/bin/queue-claim.sh --repo <repo> pr-state <url> working`. Exit 1:
review nothing and go to Step 5, which releases `pr <url> <note>` with its
stderr in the note (no decision card); that release sets the PR state
itself. The PR stays `working` through every review and fix round below,
until the release sets its final state (Step 5).

The prompts, their inputs and response formats are in
`~/.claude/skills/queue-run/references/review-and-fix.md`; Read it now. The
reviewer gets the issue, the PR and the worktree (`WORKTREE` of the report),
never the issue sub-agent's plan or report (#288, D1).

Every fix round gets `<thread-budget>` = `THREAD_BUDGET` (see "Limits").

1. Spawn the **Reviewer** with `<pre-merge-args>` = `<pr> --post` (the first
   review: a full review, MEDIUM/LOW findings as inline threads, so the fix
   round can triage them); measure it into `-review-1`. Its block is the
   first review: `VERDICT`, `FINDINGS`, `BLOCKING_REASONS` and `HEAD`, or
   "not posted" when the block is `REVIEW_NOT_POSTED` or missing. Its `HEAD`
   is `<reviewed-sha>`, the commit a re-review starts from.
2. First review `BLOCKING` with `BLOCKING_REASONS` at or above
   `HIGH_THRESHOLD` (see "Limits"): no fix round. That many blocking reasons
   more likely mean a structural problem than a list to fix; Step 5 releases
   it with a note and a decision card.
3. First review `BLOCKING` below `HIGH_THRESHOLD`: spawn the **Fix round**
   with `<comments>` = its `REVIEW_URL`; measure it into `-fix`. It fixes the
   blocking findings and triages the review's MEDIUM/LOW threads in the same
   round. On `FIXED`, spawn the Reviewer again as the delta re-review, with
   `<pre-merge-args>` = `<pr> --since <reviewed-sha> --medium-low-in-body --post`,
   measured into `-review-2`. Exactly one fix round and one re-review: the
   re-review's verdict is final. `APPROVE` ends the iteration; anything else
   goes to the human (Step 5).
4. First review `APPROVE` with open review-app threads (#430): count them
   with `~/.claude/bin/cmd-save.sh /tmp/<project>-queue-threads-<N>.json ~/.claude/bin/pr-review-threads.py list --repo <owner/name> --pr <pr>`,
   the threads with `"app_thread": true` (`<pr>` the `number` read above,
   `<owner/name>` the GitHub repository of `<repo>`; the script decides it
   from the GraphQL author type, whose login has no `[bot]` suffix). At least one:
   spawn the **Fix round** with `<comments>` = the review's `REVIEW_URL` (the
   thread round); measure it into `-fix`. On `FIXED`, a delta re-review as in
   step 3 (into `-review-2`) only when it reports `OUTSIDE_THREADS: yes` or
   `TESTS: red` (#430, D2); its verdict is final. Otherwise the `APPROVE`
   stays the final verdict. None: no thread round. A failed list (exit 3):
   no thread round either, and the release takes a note (Step 5), since
   unanswered review-app threads may remain.
5. Any other first review: no fix round. `HUMAN` wins over `BLOCKING` (D4):
   no fix round even when the review lists HIGH findings.

There is no second thread round (#503 D2, replacing #444 D1): a delta
re-review opens no MEDIUM/LOW thread (it lists them in its body, as a
follow-up or optional), so nothing is left for another round. A new HIGH
finding in the delta makes it `BLOCKING`, which goes to the human.

While a sub-agent of this step runs, the "Sub-agent running" rule of
"Pacing" holds: release nothing, claim nothing.

Then sum the tokens per phase and for the whole issue, from the files of
this iteration that measured (`agent-tokens.py --sum` adds `--json` outputs):

```bash
~/.claude/bin/cmd-save.sh /tmp/<project>-queue-tokens-<N>-review.json ~/.claude/bin/agent-tokens.py --sum <review-1> [<review-2>] --json
~/.claude/bin/cmd-save.sh /tmp/<project>-queue-tokens-<N>-fix.json ~/.claude/bin/agent-tokens.py --sum <fix> --json
```

A phase is known only when every agent in it measured; a phase with a failed
measurement gets no sum (its columns stay empty, its cost is reported
`unknown`) and is left out of the whole. The whole is the sum of the issue
part and the known phases into `/tmp/<project>-queue-tokens-<N>.json`, and
only when the issue part measured. Without Step 4c it is the issue part
alone.

### Step 5: Release

Read the labels again yourself; for an issue that skipped Step 4c the label,
not the report, decides an escalation:

```bash
~/.claude/bin/gh-save.sh /tmp/<project>-queue-labels-<N>.json issue view <N> --json labels
```

Then release in exactly one way. `agent-wip` is dropped only here, after the
outcome exists: the escalation hook treats an issue with `agent-wip` as an
autonomous run, so dropping it earlier would let a PR through unchecked.

When the whole-issue total exists, every release below carries
`--tokens /tmp/<project>-queue-tokens-<N>.json` right after `--repo <repo>`;
otherwise leave the option out. Each release comments with the totals
(or `tokens: unknown`) and appends one row to `~/.claude/queue-runs.tsv`.
Every release is `~/.claude/bin/queue-claim.sh --repo <repo> [<options>] release ...`;
the tables show it from `release` on.

An issue that went through Step 4c is released by its review outcome; the
first matching row wins. `pr <url> <note>` keeps the PR, swaps `agent-ready`
for `agent-pr` and adds `needs-human` with the text of
`/tmp/<project>-queue-review-<N>.md` in the comment: write that file first
with the Write tool (what happened, the review URLs, and the error or
`NOT_ADDRESSED` of a report). The PR is never lost. Before a `<note>`
release after a review (every row with a note but the fix round's), post the
PR's decision card ("Decision card" in `review-and-fix.md`) and put its URL
in the note. MEDIUM/LOW findings alone never give a note: the fix round
settles each one (#503 D1), and a re-review lists its new ones in its body.

| Review outcome (Step 4c) | Release |
|---|---|
| First review `APPROVE`, thread list failed (exit 3) | `release <N> pr <url> <note>`, the list error in the note |
| First review `APPROVE`, no thread round | `release <N> pr <url>` |
| First review `HUMAN` (question, options and recommendation are in the review) | `release <N> pr <url> <note>` |
| First review `BLOCKING` at or above `HIGH_THRESHOLD` (no fix round) | `release <N> pr <url> <note>`, the `BLOCKING_REASONS` count in the note |
| First review not posted | `release <N> pr <url> <note>`, the error in the note |
| Step 4c's `pr-state` backstop exited 1 (no review ran) | `release <N> pr <url> <note>`, its stderr in the note |
| Fix round (thread round included) `ESCALATED`, `FAILED` or no report | `release <N> pr <url> <note>` |
| Fix round (thread round included) `FIXED` with a `left` finding (`left (scope)` included; only a blocking finding is ever `left`) or a failed thread reply (THREADS `failed` is not `none`), or a review-app thread still open (THREADS `open` above 0), or its re-review `BLOCKING`, `HUMAN` or not posted | `release <N> pr <url> <note>` |
| Fix round (thread round included) `FIXED`, and a re-review `APPROVE` or none (a thread round without one, D2) | `release <N> pr <url>` |

These releases also pass, before `release`, each run log option that has a
value: `--review <V>` (first review: `APPROVE`, `BLOCKING`, `HUMAN`, or
`error` when not posted), `--review-final <V>` (the last re-review, same
values; left out without one), `--review-findings <FINDINGS>` (of the first review,
when a count), and `--review-tokens /tmp/<project>-queue-tokens-<N>-review.json`
and `--fix-tokens /tmp/<project>-queue-tokens-<N>-fix.json` when that phase
is known.

Every other issue:

| Situation | Release |
|---|---|
| `needs-human` is on the issue (whatever the report says) | `release <N> escalated` |
| `ESCALATED` without `needs-human` | `release <N> escalated` (it adds the label and warns) |
| `FAILED`, no usable report, or a PR URL that does not resolve to an open PR | `release <N> failed /tmp/<project>-queue-failure-<N>.md` |

`pr` swaps `agent-ready` for `agent-pr`, so the issue is not claimed again.

Every release also sets the PR state (#470): `pr <url>` makes the PR ready
for review with `queue:ready`, `pr <url> <note>` with `queue:needs-decision`;
`escalated` and `failed` give `queue:needs-decision` to an open PR closing the
issue that is still `queue:working`. A PR that closes several issues stays
`queue:working`, whatever the outcome, while another of them still has
`agent-wip`, or `agent-rework` without `needs-human`. A PR carries exactly one `queue:*` state label; the filtered
PR list shows what may be merged.

For a failure, first write `/tmp/<project>-queue-failure-<N>.md` with the
Write tool: the ERROR, ATTEMPTS and LAST_ERROR_OUTPUT of the report (or "the
sub-agent ended without a report"), and the worktree path when there is one.
`queue-claim.sh` turns it into the issue comment. A first failure adds
`agent-failed` and puts the issue back in the queue for one retry; a second
adds `needs-human` too (#188, D5). The worktree and branch of a failed run stay
in place: a retry reuses them, and a human may want to look.

A `failed` release whose ERROR is the unreadable escalation list (refine's
`Stopped: escalation list unreadable at <path>`, or Step B's
`ERROR: escalation list unreadable at <path>`; a path elsewhere in the report,
such as LAST_ERROR_OUTPUT, does not count) stops the loop after the release
(#440, D2): the gate passed, but the
sub-agent still could not read the list, and every next issue would fail the
same way.

A non-zero exit from `queue-claim.sh release` leaves labels half-changed:
report its stderr and stop the loop (see "Pacing").

After a release, reset the idle count:

```bash
~/.claude/bin/queue-budget.sh worked
```

### Step 6: Live checkout check

```bash
git -C <repo> branch --show-current
```

It must still print the branch noted in Step 1. If it does not, something
switched the checkout the session started in (in the toolkit repo, the live
one). Stop the loop (see "Pacing") and report it; do not switch it back
yourself.

### Step 7: Report

One line per iteration. A worked issue ends with its token totals (the
`summary` of the whole-issue total in parentheses, or `tokens: unknown`) and
the budget used, `<used>` of Step 0 plus this release. An idle line ends with
the `queue-budget.sh idle` output.

An issue that reached a PR names its review outcome in brackets after the PR,
and its phase costs after the total: `; review out <x>` and, after a fix
round, `, fix out <y>` (the `out` of that phase's `summary`), or
`review tokens: unknown` / `fix tokens: unknown` for a phase that did not
measure. After a `FIXED` fix round (thread round included) the brackets end
with its thread counts (#430), from its THREADS line; an `ESCALATED` or
`FAILED` round has no THREADS line, so its variants below carry no counts:
`threads <replied> replied, <resolved> resolved, <open> open`.

- `queue: #<N> -> PR <url> [review: APPROVE] (in 0.0k / cw 95k / cr 1.47M / out 15k, 4 agents; review out 4k) [budget 3/10]`
- `queue: #<N> -> PR <url> [review: APPROVE -> threads 3 replied, 3 resolved, 0 open] (in 0.0k / cw 110k / cr 1.7M / out 18k, 6 agents; review out 4k, fix out 3k) [budget 3/10]`
- `queue: #<N> -> PR <url> [review: BLOCKING -> APPROVE after fix; threads 4 replied, 4 resolved, 0 open] (in 0.0k / cw 120k / cr 1.9M / out 21k, 6 agents; review out 4k, fix out 3k) [budget 3/10]`
- the other outcomes in the same place: `[review: HUMAN]`,
  `[review: BLOCKING (<n> blocking) -> needs-human, HIGH threshold]` (no fix
  round, `<n>` its `BLOCKING_REASONS`),
  `[review: BLOCKING -> needs-human after fix]` (re-review `BLOCKING`),
  `[review: BLOCKING -> HUMAN after fix]`,
  `[review: BLOCKING -> not posted after fix (<reason>)]`,
  `[review: BLOCKING -> fix escalated]`, `[review: BLOCKING -> fix failed]`,
  `[review: not posted (<reason>)]`
- a thread round reads the same with `APPROVE` in front: with a re-review
  `[review: APPROVE -> APPROVE after threads; threads 3 replied, 3 resolved, 0 open]`
  (or `needs-human`, `HUMAN`, `not posted (<reason>)` `after threads`), and
  on `ESCALATED`, `FAILED` or no report `[review: APPROVE -> threads escalated]` or
  `[review: APPROVE -> threads failed]`; a failed reply or a thread still
  open adds `, needs-human` after the counts
- a rework iteration (its variants are in `references/rework.md`): `queue: #<N> rework PR <url> [review: APPROVE] (fixed 3, won't fix 1, rejected 1, left 0; threads 5 replied, 5 resolved, 0 open) (<summary>) [budget 4/10]`
- `queue: #<N> escalated (needs-human) (<summary>) [budget 3/10]`
- `queue: #<N> failed (first failure, back in queue) (<summary>) [budget 3/10]` or `(second failure, needs-human) (<summary>) [budget 3/10]`
- `queue: idle (empty queue) [idle 2/16]` or `queue: idle (WIP limit <open>/<limit>) [idle 2/16]`
- `queue: stopped (<why>) [<the line of queue-budget.sh stop>]`, e.g. `queue: stopped (stop: budget used up (10/10)) [runner: in 0.0k / cw 32k / cr 2.47M / out 13k, 1 agent]`

**Waiting on you.** Under the line of a worked iteration and under a stop
report, add the fixed block of PRs that wait on the human, one row per PR
with its question count and decision card link (#376):

```bash
~/.claude/bin/queue-decision-card.py waiting --repo <owner/name>
```

`<owner/name>` is the GitHub repository of `<repo>`. Print its output as it
is; it is empty when no PR waits, and then there is no block. An exit 3
becomes the one line `Waiting on you: unknown (<error>)`. Idle lines get no
block: they changed nothing.

## Pacing

`/loop` without an interval is self-paced: each iteration decides when the
next one runs (#188, D6).

- **Worked an issue** (released as pr, rework, escalated or failed): run the next
  iteration right away; the queue may hold more.
- **Sub-agent running** (a sub-agent of Step 4 or 4c launched, no completion
  notification yet):
  schedule a fallback wakeup after 60 minutes, in case no notification
  arrives. A wakeup that finds the sub-agent still running claims nothing,
  skips Step 0 (a stop file or a used-up budget never interrupts a running
  issue; the next iteration's Step 0 sees it) and schedules the next fallback.
- **Idle** (empty queue, WIP limit reached, or WIP count unknown): run
  `~/.claude/bin/queue-budget.sh idle <max-idle>`. Exit 0: schedule the next
  iteration after 30 minutes; the queue and the review backlog change slowly.
  Exit 1 (the limit is reached) or 2: stop the loop (see "Stop the loop").
- **Stop the loop** (schedule nothing, report why). One rule covers every
  stop: whenever this skill, or a reference it reads, says to stop the loop,
  for whatever reason, the loop ends here. The stops include:
  - Step 0 exits 1: the stop file exists, the session id is missing, the
    budget is used up, or the escalation list is unreadable;
  - a `failed` release caused by the unreadable escalation list (Step 5);
  - `queue-budget.sh idle` exits 1 (`<max-idle>` reached) or 2;
  - the arguments are invalid;
  - `queue-claim.sh` exits non-zero on a claim or a release, or Step 6 finds
    the starting checkout on another branch. These need a human before the
    next claim.

  On every stop, whether listed here or not, first measure this session's
  own tokens (#270):

  ```bash
  ~/.claude/bin/queue-budget.sh stop
  ```

  It appends one `runner` row to `queue-runs.tsv` (this session's main
  transcript since the loop start; the sub-agents are already in the issue
  rows), resets the session's idle count and prints `runner: <summary>`,
  `runner tokens: unknown (<why>)`, or `runner tokens: not logged (<why>)`
  when the row could not be written. Put that line in the stop report
  (Step 7). It always exits 0 and never fails the stop.

## What this skill does not do

- Merge: the human merges every PR, once it shows `queue:ready` (or after
  answering a `queue:needs-decision`).
- Claim epics: `/implement-epic` stays a human choice (#188, D7).
- Answer escalations: it releases the issue with `needs-human` and moves on.
