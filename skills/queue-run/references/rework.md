# Queue Run: rework of an agent PR

Reference for `/queue-run` when Step 1's `queue-claim.sh claim --rework`
printed `<N>` (#300). It replaces Steps 2 to 5 of the iteration; Steps 6 and 7
and "Pacing" apply as usual. `<repo>`, `<project>` and `<model>` are those of
the skill.

Rework is a new round on the PR the queue runner already opened for the
issue, after a review that arrived once the issue was released as `agent-pr`.
Only the human starts it, on the PR (#377): a reply to the PR's decision card
(`1A 2C`, or `go`) while it waits on them, or `agent-rework` on the PR, after
posting what should change (a PR review, review comments, a PR comment).
`claim --rework` finds both through the PR's closing issues and moves the
labels itself: `needs-human` off the PR and the issues, `agent-rework` from
the PR onto the issues, and puts the issue's open PR (when it is the only
one, as R1 needs) back to draft with `queue:working` (#470), so it cannot be merged during the round; the R5
release sets its final state. `agent-rework` on the issue, set by hand once it has
no `needs-human`, still works (`<toolkit-root>/docs/escalation-list.md`,
`<toolkit-root>` printed by `~/.claude/bin/toolkit-root.sh`). The loop pushes to
the existing PR branch and never opens a PR.

A PR gets one rework round (#503 D4, #508): `REWORK_ROUND_LIMIT = 1` in
`queue-decision-card.py`, counted by the round comments of R4 step 3. A
hand-back of a PR that already has one is refused by `claim --rework`
itself, before any label moves, in this order (#515): the PR in
`queue:needs-decision`, one `<!-- queue-runner -->` comment on the PR
("rework limit reached (`REWORK_ROUND_LIMIT` round): merge, close or take over
by hand"), `agent-rework` off the PR and then off its issues, which get
`needs-human` instead (so `queue-decision-card.py waiting` lists the PR), a
line on stderr. Such an
issue is never printed, so this reference never runs for it; the claim goes
on with the next candidate. The human merges, closes or takes over the PR.

The sub-agents are the **Fix round** and the **Reviewer** of
`~/.claude/skills/queue-run/references/review-and-fix.md`, with the inputs
named there; Read that file before the first spawn. The fix round gets
`<thread-budget>` = `THREAD_BUDGET` of the "Limits" table in `SKILL.md`.
`HIGH_THRESHOLD` plays no part here: a rework has no first review, and its
one re-review is final anyway. While one of them runs, the
"Sub-agent running" rule of "Pacing" holds.

## R1: Issue and PR

```bash
~/.claude/bin/gh-save.sh /tmp/<project>-queue-issue-<N>.json issue view <N> --json title,body,labels
~/.claude/bin/gh-save.sh /tmp/<project>-queue-rework-pr-<N>.json pr list --state open --limit 200 --json number,url,headRefName,createdAt,closingIssuesReferences --jq '[.[] | select(any(.closingIssuesReferences[]; .number == <N>)) | {number, url, headRefName, createdAt}]'
```

`<title>` is the issue's title. Exactly one PR in the list: it is `<pr>`
(`number`), `<pr-url>` (`url`) and `<branch>` (`headRefName`). No PR, or more
than one: start no sub-agent. Comment on the issue
(`gh issue comment <N> --body-file /tmp/<project>-queue-rework-<N>.md`, the
file starting with the line `<!-- queue-runner -->`) that the rework found no
open PR closing #<N> (or which PRs it found), then release as escalated (R5).
A closed PR is a human question, not a retry (D7).

## R2: Worktree

`git -C <repo> worktree list --porcelain`: the `worktree <path>` whose
`branch` line is `refs/heads/<branch>` is `<worktree>`. When there is none
(cleaned up after the release), make it on the remote PR branch:

```bash
git -C <repo> fetch origin <branch>
git -C <repo> worktree add <repo>-<N> <branch>
git -C <repo>-<N> branch --set-upstream-to origin/<branch>
```

`<worktree>` is then `<repo>-<N>`. When `<repo>-<N>` already exists on another
branch, or a command fails, release as failed (R5) with the command and its
output.

## R3: Review input since the last round (D6)

Save the four lists (each line one JSON object):

```bash
~/.claude/bin/gh-save.sh /tmp/<project>-queue-rework-<N>-reviews.json api repos/{owner}/{repo}/pulls/<pr>/reviews --paginate --jq '.[] | {url: .html_url, at: .submitted_at, id, state, commit: .commit_id, verdict: ((.body // "") | contains("**/pre-merge verdict: ")), marker: ((.body // "") | startswith("<!-- queue-runner -->"))}'
~/.claude/bin/gh-save.sh /tmp/<project>-queue-rework-<N>-inline.json api repos/{owner}/{repo}/pulls/<pr>/comments --paginate --jq '.[] | {url: .html_url, at: .created_at, review: .pull_request_review_id, marker: ((.body // "") | startswith("<!-- queue-runner -->"))}'
~/.claude/bin/gh-save.sh /tmp/<project>-queue-rework-<N>-pr-comments.json api repos/{owner}/{repo}/issues/<pr>/comments --paginate --jq '.[] | {url: .html_url, at: .created_at, marker: ((.body // "") | startswith("<!-- queue-runner -->"))}'
~/.claude/bin/gh-save.sh /tmp/<project>-queue-rework-<N>-issue-comments.json api repos/{owner}/{repo}/issues/<N>/comments --paginate --jq '.[] | {url: .html_url, at: .created_at, marker: ((.body // "") | startswith("<!-- queue-runner -->"))}'
```

The cutoff is the time of the last PR comment with `marker: true` (the last
round comment, R4, or the decision card, which starts with the marker too
and keeps its creation time when it is edited), or the PR's `createdAt` when
there is none. `<comments>`
is, one URL per line:

- every review, inline comment, PR comment and issue comment after the
  cutoff with `marker: false`, except a review in `PENDING` state, a review
  whose inline comments (the rows of the inline list whose `review` is its
  `id`) are at least one and all have `marker: true`, and an inline comment
  whose `review` is one of the selected reviews (the fix round fetches those
  through the review). A thread reply of the loop or its sub-agents
  (`pr-review-threads.py`, #378) is an inline comment with the marker, and
  GitHub wraps each one in a `COMMENTED` review of its own with an empty
  body: that review is no review input;
- the re-review named in the last round comment, when its verdict there was
  not `APPROVE`: it was posted before that comment, but no round addressed it;
- the decision card (the PR comment whose body starts with
  `<!-- queue-runner -->` and then `<!-- queue-runner:decisions -->`), when a
  PR comment of the list above answers it: the card holds the questions the
  answer's numbers and letters refer to.

Empty: start no sub-agent. Comment on the issue as in R1 that there is no
review input since the cutoff, and release as escalated (R5).

`<reviewed-sha>`, where the re-review of R4 starts (#507 D3), is the
`commit` of the last review with `verdict: true` (the last `/pre-merge`
review of the PR, before or after the cutoff). When there is none, the
re-review is a full one with the same body opt-in:
`<pre-merge-args>` = `<pr> --medium-low-in-body --post`.

## R4: Fix round, re-review, round comment

1. Spawn the **Fix round** with `<N>`, `<title>`, `<repo>`, `<pr>`,
   `<pr-url>`, `<worktree>`, `<branch>` and `<comments>`; measure it into
   `/tmp/<project>-queue-tokens-<N>-fix.json` as in Step 4b. Its prompt ends
   the round with `/retro <N> auto` on the PR branch (its "Retro" section), so
   the rework's learnings land in this PR and its `## Retro` section; the
   re-review below sees that commit too.
2. Read the labels as in Step 5 now, before any re-review: `needs-human` on
   the issue at this point can only come from the fix round (the claim
   required it absent), so it counts as `ESCALATED`. Note it for R5.
   `FIXED` without that label: spawn the **Reviewer** as the delta
   re-review, `<pre-merge-args>` = `<pr> --since <reviewed-sha>
   --medium-low-in-body --post` (R3); measure it into `-review-1`. Exactly
   one fix round for the review input and one re-review, whose verdict is
   final: no thread round follows it, since it opens no MEDIUM/LOW thread
   (#503 D2). `ESCALATED` (reported, or by the label), `FAILED` or no
   report: no re-review and no round comment, so a retry or the human's
   answer sees the same input again; go to R5.
3. After a `FIXED`, the loop session posts the round comment (D8): Write
   only its body to `/tmp/<project>-queue-rework-round-<N>.md`, then post it
   with the script, which puts the marker line and the round heading above
   it (#515 D4):

```bash
~/.claude/bin/cmd-save.sh /tmp/<project>-queue-rework-round-<N>-result.json ~/.claude/bin/queue-decision-card.py round --repo <owner/name> --pr <pr> --body-file /tmp/<project>-queue-rework-round-<N>.md
```

   Exit 3 (a gh error, `"stage": "create"` in the result) is a failed
   release (R5) with that result; exit 2 means the body file is empty or
   starts with the marker: fix the file and post again. The body is built
   from the `ROUND` lines of the fix report and the re-review:

```
Addressed: <the <comments> URLs>
Re-review: <VERDICT> <REVIEW_URL>, or "not posted: <ERROR>"
Review threads: <replied> replied, <resolved> resolved, <open> open

Fixed:
- <sha>: <finding>
Rejected:
- <finding>: <reason>
Won't fix:
- <finding>: <reason>
Left for the human (the questions are on the decision card, R5):
- <finding>: <question>; options: <options>; recommendation: <one>
- <finding>: scope unclear: <why>
Follow-ups (out of scope, not blocking):
- #<issue>: <finding>
```

`Review threads` is the THREADS line of the fix report (#430): the fix
round answers every open thread of the review app, not only those of the
input since the cutoff, triages a MEDIUM/LOW one by effort and impact within
`THREAD_BUDGET` (#503 D1) and resolves a rejected, won't fix or follow-up
one; a human reviewer's rejected thread stays open. A heading with no
entries says `none`. Only a blocking finding (or a human's comment) is ever
left for the human; a `left (scope)` line counts as a `left` finding in R5;
a `followup` or `wontfix` line never does. The marker line that `round`
writes first is how R3 of the next round finds the cutoff. The marker line
and the heading are also what `queue-decision-card.py` counts against
`REWORK_ROUND_LIMIT`; `round` writes them from the same constants, so never
write them by hand or post the comment with `gh pr comment`. Once this comment
is posted, the PR had its rework round and `claim --rework` refuses the next
hand-back. A round without `FIXED` posts none, so it keeps its retry.

Tokens: sum the files that measured, as in Step 4c, into `-review.json` and
`-fix.json`, and both phases into `/tmp/<project>-queue-tokens-<N>.json` when
every agent of this iteration measured.

## R5: Release

Release in exactly one way; the first matching row wins. Two sources can put
`needs-human` on the issue during a round, and only the first decides a row:

- the **fix round** (an escalation it posted on the issue): read in R4
  step 2, before the re-review;
- the **re-review** (`/pre-merge --post` puts it on the PR and the issue
  with a `HUMAN` verdict): never read as a label here; its verdict decides.

Each release is `~/.claude/bin/queue-claim.sh --repo <repo> [<options>] release ...`
with the options of Step 5 that have a value: `--tokens` (the whole),
`--review-final <V>` (the re-review: `APPROVE`, `BLOCKING`, `HUMAN`, or
`error` when not posted), `--review-tokens` and `--fix-tokens`. A rework has
no first review: leave out `--review` and `--review-findings`.

| Situation | Release |
|---|---|
| No open PR, more than one, or no review input (R1, R3) | `release <N> escalated` (adds `needs-human`) |
| First fix round `ESCALATED`, or `needs-human` set by it (the R4 step 2 read, before any re-review) | `release <N> escalated` |
| Worktree not usable (R2), first fix round `FAILED` or no report | `release <N> failed /tmp/<project>-queue-failure-<N>.md` |
| Re-review `BLOCKING`, `HUMAN` (its own `needs-human` included) or not posted, or a `left` finding (only a blocking finding or a human's comment is ever `left`), a failed thread reply (THREADS `failed` is not `none`) or a review-app thread still open (THREADS `open` above 0) | `release <N> rework <pr-url> /tmp/<project>-queue-review-<N>.md` |
| Re-review `APPROVE` and none of the above | `release <N> rework <pr-url>` |

MEDIUM/LOW findings alone never give a note: the fix round settled each one
(#503 D1), and the re-review lists its new ones in its body.

`rework` swaps `agent-rework` for `agent-pr` and makes the PR ready for
review with `queue:ready`; with the note it adds `needs-human`, puts the note
in the issue comment and gives the PR `queue:needs-decision` instead.
`escalated` and `failed` give `queue:needs-decision` to the PR when it is
still `queue:working` (#470). A PR that closes several issues stays
`queue:working`, whatever the outcome, while another of them still has
`agent-wip`, or `agent-rework` without `needs-human`; the last release sets
its final state. Before a `rework`
release with a note, post the PR's decision card ("Decision card" in
`review-and-fix.md`; the questions of the `left` lines, `scope` for the `left (scope)` ones, `--gates` and the
`rejected` lines of blocking findings for a `BLOCKING` re-review, `--human` for a `HUMAN` one).
Then write the note with the Write tool: the re-review verdict and URL, the
round comment's URL, the decision card's URL and each `left` finding. `escalated` and `failed` keep `agent-rework`: a first
failure gets its one retry through the next `claim --rework`, a second one
adds `needs-human` (D5). A release with `needs-human` waits for the human's
next hand-back on the PR; the claim only counts a reply posted after the
loop's last marker comment on the PR or the issue, so the reply this round
answered never starts another. After a `rework` release the PR has its
round comment, so it reached `REWORK_ROUND_LIMIT`: a later hand-back is
refused by `claim --rework` (see the intro), and the PR is the human's to
merge, close or take over. Every rework release counts toward `--budget` (D2).
Then `queue-budget.sh worked` as in Step 5.

## Report line (Step 7)

`queue: #<N> rework PR <url> [review: APPROVE] (fixed 3, won't fix 1, rejected 1, left 0; threads 5 replied, 5 resolved, 0 open) (<summary>; review out <x>, fix out <y>) [budget 4/10]`

The counts are the `ROUND` lines, the thread counts the THREADS line of the
fix report. Other outcomes in the same place:
`[review: BLOCKING, needs-human]`, `[review: HUMAN, needs-human]`,
`[review: APPROVE, needs-human (left 1)]`,
`[review: not posted (<reason>), needs-human]`. Without a fix round:
`queue: #<N> rework escalated (<no open PR | nothing to address | fix escalated>) (<summary>) [budget 4/10]`
or `queue: #<N> rework failed (first failure, back in queue) (<summary>) [budget 4/10]`.
