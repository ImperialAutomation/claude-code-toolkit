---
name: refine
description: Refine a GitHub issue through interactive Q&A to sharpen scope and acceptance criteria
argument-hint: <issue-number> [auto]
user-invocable: true
---

# Refine GitHub Issue

Refine an existing GitHub issue through interactive Q&A to produce clear scope, acceptance criteria and a size estimate, ready for `/decompose` or `/implement`. Every decision taken along the way is recorded in the issue, and a parent's refinements are carried into the sub-issues they affect.

## Input

The user provides: `$ARGUMENTS`

- `<N>`: the issue number, the first word.
- `auto` (optional second word): run without questions and without a confirmation stop. See [Auto mode](#auto-mode).

`<project>` below is the basename of the working directory, lowercase, non-alphanumerics replaced by `-`.

## Decision entries

Every decision point is recorded as an entry in a `## Decisions` section of the issue body. The body is the source of truth (`rules/git-pr-workflow.md`): whoever implements the issue later reads why a direction was chosen, and a retro can review the choices across issues. The format is identical in a parent and in its sub-issues:

```markdown
### D<n>: <decision point as a question>
- **Status:** active | superseded by D<m>
- **Origin:** #<issue where the decision was made>, <YYYY-MM-DD>
- **Options:**
  | Option | Pros | Cons |
  |---|---|---|
  | A: <option> | <pros> | <cons> |
- **Recommendation:** <option>, because <rationale>
- **Choice:** <option> (HIL) | <option> (no HIL: delegated | agent default | auto)
```

**What gets an entry:**

| Situation | `Choice` |
|---|---|
| The user picked an option | `<option> (HIL)` |
| The user delegated ("you pick") | `<option> (no HIL: delegated)` |
| The agent chose on its own and the choice affects scope, acceptance criteria or approach | `<option> (no HIL: agent default)` |
| Auto mode | `<option> (no HIL: auto)` |

An agent choice that affects none of scope, acceptance criteria or approach gets no entry.

**IDs** are numbered per issue where the decision originates: `D1`, `D2`, and so on. A sub-issue that receives a parent decision keeps the parent's ID and `Origin`, so the same decision is recognisable everywhere. A decision made on the sub-issue itself takes the next ID that is free in that sub-issue.

**Append only.** A re-run on an issue that already has a `## Decisions` section appends new entries after the existing ones. When a decision changes, the old entry stays and only its `Status` line becomes `superseded by D<m>`; the new entry gets the next free ID. No entry is ever deleted, and no other line of an existing entry is rewritten. Reversed decisions are the ones a retro most wants to see.

**No em-dashes** in anything this skill writes to an issue: use a colon, a semicolon, commas or two sentences instead.

## Phase 1: Understand Current State

1. Fetch issue details: `~/.claude/bin/gh-save.sh /tmp/<project>-issue-<N>.json issue view <N> --json title,body,labels,assignees,comments`, then use the Read tool to read it. An open escalation from an earlier auto run is handled first: see [Re-run after an escalation](#re-run-after-an-escalation).
2. If the body has a `## Decisions` section, read its entries: they are settled unless the user reopens them, and they fix the next free `D<n>`.
3. Assess what's already defined and what's missing:
   - Action-oriented title?
   - Clear context (why this change)?
   - Defined scope (what's in/out)?
   - Specific, testable acceptance criteria?
   - Appropriate size for a single PR?
4. Detect sub-issues from two sources only:
   - the native GitHub sub-issues: `~/.claude/bin/gh-save.sh /tmp/<project>-sub-issues-<N>.json api repos/{owner}/{repo}/issues/<N>/sub_issues`, then Read it;
   - task-list items in the body: `- [ ] #M` and `- [x] #M`.

   A loose `#M` anywhere else in the body ("see #115") is not a sub-issue. In interactive mode, show the detected list (number, title, state) and let the user add or remove items. In auto mode, use the list as detected.
5. Explore the codebase for context:
   - Read relevant source files, models, patterns
   - Identify technical constraints and dependencies
   - Find related features or prior art

## Phase 2: Refinement

Ask focused questions to fill the gaps. Cover:

- **Scope boundaries**: What's included vs. excluded?
- **Acceptance criteria**: How do we verify this works? What edge cases matter?
- **Technical approach**: Should this follow existing patterns? Any constraints?
- **Dependencies**: Does this require other work to be done first?
- **Size**: One PR by default. Recommend a split only when the parts are independently mergeable (each merges and works without the other) AND independently verifiable (each has its own test or check), and name that reason in the recommendation. Size, effort or "cleaner history" is not a reason. Same rule as `/implement` Phase 1.

**Interaction style:**
- Ask ONE question at a time; don't overwhelm with a wall of questions
- When feasible, offer 2-3 concrete options instead of open-ended questions
- Present each option in a table with its key characteristics and trade-offs (columns: Option | Pros | Cons). This is also the `Options` table of the decision entry
- State your recommendation explicitly with a brief rationale
- Validate understanding incrementally before moving on

Record every decision point as an entry (see [Decision entries](#decision-entries)) as soon as it is settled, including the agent-default choices you make without asking.

Iterate until the issue is sharp enough to implement or decompose.

## Phase 3: Propose Updated Issue

Present the complete refined issue body with:
- Updated title (if the original is vague)
- Context section (why)
- Scope section (what's in/out)
- Acceptance criteria (specific, testable checkboxes)
- `## Decisions` section: existing entries unchanged except superseded `Status` lines, new entries appended
- Labels suggestion
- Size estimate (S/M/L)
- Recommendation: ready for `/implement` or needs `/decompose` first

Highlight what changed compared to the original.

**Sub-issues.** Decide per detected sub-issue whether a decision applies to it, judged by its scope (read its body; a task-list item has no body yet, so fetch it with `gh-save.sh` as in Phase 1). Untouched sub-issues stay untouched. When in doubt, include it in the list below rather than dropping it silently. List the affected sub-issues and, per sub-issue, which decision IDs apply. Their proposed bodies are produced in Phase 4 and shown before they are written.

**Parent body when decisions move to sub-issues.** The full entries go into each sub-issue they apply to. The parent keeps entries for decisions that apply to the parent itself; for decisions that only apply to sub-issues, add a short summary (`D<n>: <question> → <choice>, see #M`) only when that adds value.

STOP HERE and ask for confirmation before updating. Auto mode does not stop.

## Phase 4: Update Issues

After approval (in auto mode, directly):
1. Write updated body to `/tmp/<project>-issue-body-<N>.md` using the Write tool
2. Update: `gh issue edit <N> --body-file /tmp/<project>-issue-body-<N>.md`
3. Update title if needed: `gh issue edit <N> --title "..."`
4. Add/update labels if needed: `gh issue edit <N> --add-label "label"`

### Propagate to sub-issues

For each affected sub-issue `M`, produce an updated body: its scope and acceptance criteria adjusted to the decisions, and the full decision entries added to its `## Decisions` section (parent ID and `Origin` kept, existing entries treated append-only as above).

**Inline or sub-agents.** Use one sub-agent per sub-issue when 3 or more sub-issues are affected, or when a sub-issue needs codebase reading that Phase 1 did not already do. Otherwise work inline. Each sub-agent receives:
- the sub-issue number `M` and the repository;
- the decision entries that apply, verbatim;
- the instruction to fetch the current body to `/tmp/<project>-issue-<M>.json`, keep the entry format and the append-only rule, use no em-dashes, and return the proposed body without editing the issue.

Then, per sub-issue:
1. Interactive mode: show the proposed change and wait for approval. Nothing is written unseen.
2. Write the body to `/tmp/<project>-issue-body-<M>.md` and run `gh issue edit <M> --body-file /tmp/<project>-issue-body-<M>.md`.

### Issue branch

Create the issue branch now, so the retro below has a branch to commit on and `/implement` continues on it (#422, D4). Run the procedure `/implement` uses, `~/.claude/skills/implement/references/issue-branch.md`, Step 1 and Step 2, without a hint. `<slug>` is the short kebab-case summary of the (updated) title.

- An existing `issue-<N>-*` branch or worktree is reused, as `/queue-run` creates one before refining.
- Uncommitted changes in the tree: no branch is created (D7). Say so in the report; the retro then takes the PR route.
- In the toolkit repo the branch lives in the sibling worktree `../<repo>-<N>`; the live checkout stays on `main`.

Skip this for an issue that `/decompose` is recommended for: its work happens on the sub-issues' branches.

### Report

Report what was changed in the parent and each sub-issue, the issue branch and its worktree (`Issue branch: <branch> in <worktree>`, or why none was created), and recommend the next step (`/implement` or `/decompose`).

### Retro

End with `/retro <N>` (Skill tool, skill `retro`): its project docs are committed on the issue branch just created and ship with the feature PR. Auto mode ends with `/retro <N> auto` instead. An escalating, waiting or stopped auto run (nothing written) runs no retro.

## Auto mode

`/refine <N> auto` runs the same phases without a human in the loop:

- **Phase 1:** the detected sub-issue list is used as is.
- **Phase 2:** no questions. For every decision point, first run the [escalation check](#escalation-stop); if it does not escalate, adopt your own recommendation and record it with `Choice: <option> (no HIL: auto)`.
- **Phases 3 and 4:** no confirmation stop. The parent and the affected sub-issues are written directly, the issue branch is created as in interactive mode, and the run ends with `/retro <N> auto`.
- **End with a summary:**

  ```markdown
  | ID | Decision | Adopted | Rationale |
  |---|---|---|---|
  | D<n> | <question> | <option> | <one line> |

  Edited: #<N>, #<M>, ...
  ```

  An escalating run replaces the `Edited:` line with `Escalated: <question> (category <k>), <comment URL>`, and its table holds no rows that were written, because nothing was. A run that could not read the escalation list ends with `Stopped: escalation list unreadable at <path>` instead (see [Escalation stop](#escalation-stop)).

### Escalation stop

Every auto run, whoever started it and whatever the labels on `<N>`, checks each decision point before adopting it.

**Read the list first.** The categories live in `<toolkit-root>/docs/escalation-list.md` (the single source; read it there, it is not repeated here). The skill runs in a project repo, so a bare `docs/` path does not resolve: `<toolkit-root>` is what `~/.claude/bin/toolkit-root.sh` prints (the parent directory of the resolved `~/.claude/skills` symlink; the wrapper runs without a prompt). Read the list before the first decision point. When it cannot be read (`toolkit-root.sh` fails, no symlink, no file, a Read error), the run stops there: it adopts no decision, writes nothing (no issue body, label or comment), runs no retro and ends with `Stopped: escalation list unreadable at <path>`. A check on the `(HIL)` rule alone is not an escalation check.

The run escalates when:

- the decision point falls in one of the categories of the list, or
- adopting it would change an active entry whose `Choice` ends in `(HIL)`. Auto mode never supersedes a human decision; this is escalated as category 5, a conflict with an earlier explicit decision.

On the first decision point that escalates, the run stops there:

1. Write the comment to `/tmp/<project>-escalation-<N>.md` and post it with `gh issue comment <N> --body-file /tmp/<project>-escalation-<N>.md`. One comment per run, in this shape:

   ```markdown
   <!-- refine-escalation -->
   ## Escalation: <decision point as a question>

   **Category:** <k>: <category name from the list>

   | Option | Pros | Cons |
   |---|---|---|
   | A: <option> | <pros> | <cons> |

   **Recommendation:** <option>, because <rationale>

   Answer with the option in a comment below, then re-run `/refine <N> auto` or `/refine <N>`.
   ```

   For a `(HIL)` conflict, name the entry (`D<n>`) and its current choice in the question.
2. Add the label: `gh issue edit <N> --add-label needs-human`.
3. Stop. Phases 3 and 4 do not run: the body and title of `<N>` and of every sub-issue stay exactly as they were. Decisions adopted earlier in this run are not written either; the next run derives them again.

### Re-run after an escalation

An escalation is open when `<N>` has the `needs-human` label and its comments hold a `<!-- refine-escalation -->` comment. The answer is any comment posted after the most recent one; take the option it names. A comment carrying `<!-- queue-runner -->` is never an answer: the queue runner posts one when it releases the issue (with the run's token cost); skip it as if it were not there. A reply from which no option can be read counts as not answered.

- **Answered:** record the decision as a new entry with the comment's question, options and recommendation and `Choice: <option> (HIL)`, with the next free `D<n>`; if the answer reverses a `(HIL)` entry, that entry's `Status` becomes `superseded by D<m>` (the human decided, not the agent). Remove the label with `gh issue edit <N> --remove-label needs-human` when the body is written in Phase 4, then continue the run as usual.
- **Not answered** (auto mode): post nothing and change nothing. End with `Waiting: <question>, <comment URL>`.
- An interactive run (`/refine <N>`) may instead put the open question to the user directly; the answer is recorded the same way, as `(HIL)`.
