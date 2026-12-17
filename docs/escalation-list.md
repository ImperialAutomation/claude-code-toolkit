# Escalation list

Agents working the issue queue decide everything themselves, except the
categories below. A question that falls in one of them is not answered by the
agent: it becomes an issue comment holding the question, the options and the
recommendation, the issue gets the `needs-human` label, and the run stops.

The review of a PR (`/pre-merge`, also Step 4c of `/queue-run`) applies the
same list: a hit in categories 1 to 5 gives the verdict `HUMAN`, unless every
linked issue carries its `approved:<key>` label (category 5 is never
approved by a label). An `UNVERIFIABLE` acceptance criterion and a failing
runtime check give `HUMAN` too.
`HUMAN` wins over `BLOCKING`, so no fix round runs first. With `--post` the
question, the options and the recommendation open the app's review on the PR
(a `COMMENT`), and `needs-human` goes on the PR and every linked issue. What
you do per verdict: `docs/review-app-runbook.md`, "Use".

This list is the single source for `/refine`, `/implement` and the queue
runner. Change it here, not in a skill.

## Categories

1. **Widening permissions**: a hook or allowlist change that approves more
   without a prompt. Narrowing (a deny with a hint, removing an approval) is
   decided by the agent, because the worst case is an extra prompt.
2. **Public-repo leakage**: anything that could carry project names, internal
   paths or project issue references into this repo.
3. **Breaking an interface**: renaming or removing a script, or changing its
   arguments, while skills or downstream repos call it.
4. **Global behavior**: new or changed `rules/` and global CLAUDE.md content,
   because it affects every session in every project.
5. **Scope change**, or a conflict with an earlier explicit decision.

## Enforcement

Categories 1 to 4 are checked on the diff by `bin/escalation-check.sh
[--repo <worktree>] [--base <branch>]`. It compares HEAD with its merge base
against the base branch (`origin/<base>` when it exists) and prints one line
per hit, `<key>  <file>  <reason>`; exit 1 on any hit, 0 when clean, 2 when the
diff cannot be computed. Category 5 cannot be read from a diff and stays agent
judgment.

| Category | Key | Check |
|---|---|---|
| 1. Widening permissions | `permissions` | Any change to a file that can approve or that enforces the check: `bin/hook-auto-approve-bash.py` and its `.sh` wrapper, `claude-md/settings-global.jsonc`, `claude-md/settings-template.jsonc`, `.claude/settings*.json`, `bin/escalation-check.sh`, `bin/hook-escalation-check.sh`. Deny-only hooks and test files do not count. A diff cannot tell widening from narrowing, so this over-escalates on purpose |
| 2. Public-repo leakage | `leakage` | Added lines matched against the denylist (below). A missing or unreadable denylist, or an invalid pattern, is a hit |
| 3. Breaking an interface | `interface` | A file under `bin/` or `skills/` deleted or renamed, or a changed `argument-hint:` in a modified `SKILL.md`. `bin/tests/` and `bin/test-*` excluded |
| 4. Global behavior | `global` | Any change under `rules/` or `claude-md/` |
| 5. Scope change | – | Not detectable |

`bin/hook-escalation-check.sh` (PreToolUse, matcher `Bash`, registered in
`claude-md/settings-global.jsonc`) runs the check when a PR is opened with
`git-push-pr-merge.sh` or `gh pr create` at command position. It reads every
`Closes|Fixes|Resolves #N` from the PR body (`--body-file`, or the command
text for an inline body) and fetches those issues' labels:

- **Autonomous** (a closed issue has `agent-wip`): a hit whose category lacks
  `approved:<key>` on every `agent-wip` issue denies the call, with the hint to
  post the question, the options and the recommendation as an issue comment,
  add `needs-human` and stop. Approved hits pass and are listed on stderr.
- **Interactive** (no `agent-wip`, or no closing keyword): hits are listed on
  stderr and nothing is blocked.
- A missing body file, or labels `gh` cannot fetch, deny: autonomous and
  interactive cannot be told apart then. The hook denies, never asks, because
  an ask hangs an unattended session.

### Denylist

`~/.claude/escalation-denylist`, per machine. It lives outside the repo and
outside the symlinked directories on purpose: a denylist in this public repo
would itself be the leak. Format: one case-insensitive extended regex per line;
lines starting with `#` are comments, blank lines are skipped.

```
# client and project names
acme-(webshop|portal)
internal\.example\.com
```

A leakage hit names the file, the added line's number and the denylist line
number, never the matched text, so the hit can be quoted in a public issue.

## Labels

| Label | Meaning |
|---|---|
| `agent-ready` | An agent may pick this up. The queue runner claims the highest `priority:*` label first (`critical`, `high`, `medium`, `low`), the oldest first within one priority |
| `priority:*` | Required for a claim: an `agent-ready` issue without one is never claimed |
| `needs-triage` | Missing a type or priority label. The queue runner adds it to an `agent-ready` issue without a priority label; it never removes it, and only the priority label decides whether an issue is claimed |
| `agent-backlog` | Triaged as agent-doable, but not released to the queue: the runner ignores it. Release by swapping it for `agent-ready`; this is how the human meters the queue's token spend |
| `agent-wip` | Claimed by a session; others skip it |
| `needs-human` | Blocked on a decision; a comment, or the review of a `HUMAN` verdict, holds the question, the options and the recommendation. The review also puts it on the PR |
| `agent-failed` | Agent run failed on this issue; a second failure adds needs-human. The queue runner claims it once more (one retry) |
| `agent-pr` | The queue runner opened a PR for this issue; it replaces `agent-ready`, so the issue is not claimed again. When the PR is closed unmerged, a human swaps it back for `agent-ready` |
| `agent-rework` | Set only by a human, on the PR or the issue: the issue's open agent PR needs another round (on the PR, the runner moves it onto the issue). The queue runner claims it before any `agent-ready` issue and without the WIP limit, pushes a fix round to the existing PR branch, re-reviews it and swaps the label for `agent-pr` (plus `needs-human` when the re-review or a blocking finding needs a human). A failed or escalated rework keeps it. One round per PR (`REWORK_ROUND_LIMIT`): after that the runner refuses it and removes it ("Back to the loop after a review") |
| `approved:permissions` | Human approved a category 1 hit on this issue |
| `approved:leakage` | Human approved a category 2 hit on this issue |
| `approved:interface` | Human approved a category 3 hit on this issue |
| `approved:global` | Human approved a category 4 hit on this issue |

These are issue labels. The PR label `agent-authored` is separate: `/implement`
puts it on every PR it opens (creating it when the repo lacks it), and
`bin/agent-pr-wip.sh` counts the open ones against the agent PR WIP limit,
which the queue runner checks before a claim. The limit is 3, or the
`--max-prs N` of `/queue-run` (passed as `agent-pr-wip.sh --limit N`). It is a
separate brake from the loop's issue budget (`--budget`): the WIP limit
protects review time, the budget protects tokens (#251, D6).

A loop PR also carries exactly one PR state label, set by
`bin/queue-claim.sh` at every transition (#470) and created in the
repository when missing:

| PR label | Meaning |
|---|---|
| `queue:working` | A sub-agent of the loop works on the PR; it is a draft, so GitHub does not merge it. From the moment the PR is opened, or `claim --rework` claims its issue, until the release (of the last issue it closes that still has `agent-wip` or `agent-rework`) |
| `queue:needs-decision` | Ready for review, but a decision of yours comes first: the release had a note (`needs-human`), or the run escalated or failed while the PR was `queue:working` |
| `queue:ready` | Ready for review and to merge: the release had no note |

### Back to the loop after a review (#300)

Every review of an agent PR after its release passes the human: their own
review, a `/code-review` they ran, a `HUMAN` verdict of the queue runner's
review, or a re-review that stayed `BLOCKING` and added `needs-human`. To
hand the PR back to the loop:

1. Post what should change on the PR: a review, review comments, or a PR
   comment.
2. Hand it back, on the PR: reply to its decision card with your choices
   (`1A 2C`, or `go` on a card without questions), or add `agent-rework` to
   the PR. A reply counts only while the PR waits on you (`needs-human` on
   the PR or its issue) and only when it is newer than the card's last edit
   and the loop's last comment.

You never edit issue labels for this (#377): the next `/queue-run`
iteration (`queue-claim.sh claim --rework`) takes `needs-human` off the PR
and its issues and moves `agent-rework` onto the issues. Adding
`agent-rework` to the issue yourself, once it has no `needs-human`, works
too. The iteration claims the issue, addresses the review input (your reply
included) posted since its last round comment on the PR,
and lists per finding what it fixed, rejected, declined (won't fix), filed
as a follow-up or left for you in a new round comment. A rework release
counts toward `--budget` like any other release. The human still merges.

**What reaches you from a queue review (#503).** The limits named here,
`THREAD_BUDGET` and `HIGH_THRESHOLD`, are defined in the "Limits" table of
`skills/queue-run/SKILL.md`. A MEDIUM/LOW finding never needs you: the fix
round settles each review-app thread by effort and impact (fixed, won't
fix, a follow-up issue, or rejected) and resolves it; past `THREAD_BUDGET`
threads per PR the rest become follow-up issues without a fix attempt. A
re-review is a delta review of the commits since the reviewed head and
lists its new MEDIUM/LOW findings in its body, never as threads, so no
further round follows. A follow-up issue has no label: triage it yourself.
A PR gets `needs-human` and a decision card only for a `HUMAN` verdict, a
`BLOCKING` that survived its one fix round, a first review with
`HIGH_THRESHOLD` or more blocking reasons (no fix round runs then), a
blocking finding left for you, or a failed or escalated step. Threads you
open yourself keep the old rule: the loop answers them and leaves a
rejected one open for you.

**One rework round per PR (#503, #508).** The cap is `REWORK_ROUND_LIMIT = 1`
in `bin/queue-decision-card.py`, which also decides what counts as a round: a
round comment on the PR (`<!-- queue-runner -->`, then `## Queue runner:
rework round`), which `queue-decision-card.py round` posts with those two
lines from the constants it counts by. Only a fixed round posts one, so a
rework that escalated or failed keeps its retry. A later hand-back of that
PR, on the PR or by `agent-rework` on the issue, is refused: `claim --rework`
puts the PR in `queue:needs-decision`, posts one comment on the PR ("rework
limit reached (`REWORK_ROUND_LIMIT` round): merge, close or take over by
hand"), and takes `agent-rework` off the PR and then off its issues, which
get `needs-human` instead, so the PR shows under "Waiting on you". A step
that fails stops the refusal there, and the next claim retries it. Then
it is yours: merge the PR as it is, close it, or finish it by hand. A later
`claim --rework` leaves the refused PR alone; a new hand-back is refused the
same way.

## Recalibration

The list is not fixed. A category the human always accepts drops off; a
category whose agent decisions get reverted is added. The measurement script
`bin/decision-metrics.py` supplies the numbers.
