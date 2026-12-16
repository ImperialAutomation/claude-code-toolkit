---
name: retro
description: End-of-session retrospective. Captures knowledge from any working session (debug, implementation, config, deployment) as reusable scripts, CLAUDE.md procedures, or skill proposals. Run before ending a session to prevent knowledge loss.
argument-hint: [issue-number] [auto] [focus-area]
user-invocable: true
---

# Session Retrospective

Capture operational knowledge from the current session before it is lost to compaction. Turn lessons learned into permanent, reusable artefacts.

## Input

`$ARGUMENTS`, every part optional, in this order:

- `<N>`: an issue number, when the first word is a number. The retro belongs to that issue's work, and its project docs go on the issue branch when there is one (see [Route](#route)).
- `auto`: run without questions. See [Auto mode](#auto-mode).
- A focus area (e.g. "auth", "deployment", "database"): the rest. If given, narrow the retro to that topic. If empty, review the full session.

`<project>` below is the basename of the working directory, lowercase, non-alphanumerics replaced by `-`.

## When it runs

In the issue workflow the retro runs at the end of each phase, so its learnings ship with the feature PR instead of in PRs of their own (#422):

- `/refine <N>` ends with `/retro <N>`, after it created the issue branch;
- `/implement <N>` ends with `/retro <N>`, after it opened the PR;
- `/queue-run` runs `/retro <N> auto` after refine, implement, its fix round and its rework.

**After processing review findings by hand** (a `/code-review` or `/pre-merge` run, a human review), run `/retro <N>` yourself once the fixes are pushed: no skill owns that step, so it is a habit, not an automatism (D5).

## Route

Before Phase 1, decide where project docs will go:

```bash
~/.claude/bin/retro-pr.sh --repo <project-root> route [--issue <N>]
```

`<project-root>` is the top level of the working directory; `--issue <N>` only when `<N>` was given. It changes nothing (`--help` for the details).

- `ROUTE: issue-branch` with `WORKTREE:`, `BRANCH:` and `ISSUE:`: project docs are committed on that branch, in that worktree, and ship with the feature PR. That worktree is the project root for everything below (`docs/development/`, CLAUDE.md, `scripts/`): read and draft against its versions. In the toolkit repo it is the sibling `../<repo>-<N>`, not the live checkout.
- `ROUTE: pr`: project docs go through `retro-pr.sh prepare`/`publish` as their own PR, from a `retro-*` worktree. Its stderr says why the issue branch did not qualify (a base, protected or non-issue branch, the live checkout); name that reason in the summary.
- Exit 1 (two trees on `issue-<N>-*`, or no repository): show its stderr. Interactive: ask which tree is meant. Auto: take the PR route's rules (project docs become proposals) and name the error in the report.

## Phase 1: Analyse the Session

Review the conversation for knowledge worth preserving. Look for:

**From debug sessions:**
- Multiple approaches were tried before one worked
- A workaround was discovered for a known limitation
- A specific sequence of steps was required (auth flow, API call order, environment setup)
- Configuration or credentials were needed in a non-obvious way

**From implementation sessions:**
- An architectural decision was made after evaluating alternatives (capture the reasoning, not just the choice)
- A library or tool required non-obvious configuration
- A pattern emerged that should be followed consistently (e.g. how to add a new API endpoint, how to structure a migration)
- Integration between components required a specific approach (e.g. order of initialisation, correct event to hook into)

**From deployment/config sessions:**
- Infrastructure required a specific setup sequence
- Environment variables or service configuration that was non-trivial to get right
- Permissions, networking, or DNS that required specific steps

For each finding, summarise:
- **Problem:** what was being attempted
- **Failed approaches:** what did not work and why
- **Working solution:** what finally worked
- **Root cause:** why the working approach succeeds

If the session had no knowledge worth capturing, say so. Do not invent artefacts.

## Phase 1b: Permission Friction

Run the friction scanner to surface allowlist gaps the conversation itself won't mention:

```bash
python3 ~/.claude/bin/permission-friction.py --days 30
```

(Or via venv: `~/.claude/bin/venv-run.sh python ~/.claude/bin/permission-friction.py --days 30`.)

This scans the current project's transcripts and reports total Bash calls, an estimated prompted count, explicit denials, and the top prompt-causing patterns — grouped by command and the specific construct that defeated matching (no allow rule, unmatched chain segment, a single-segment `cd`-prefix, command substitution, heredoc). No hardcoded allowlist: it derives rules live from the merged global + project + local `settings.json` files.

**For a compound command, the row names the segment that actually defeats matching, not the chain's first token.** `grep ... | head; sed ...` is a `sed` problem: `grep` and `head` are already approved, so a remedy aimed at `grep` fixes a command that never prompted. Each row carries a `culprit` (the token a rule or wrapper must name) and a `culprit_example` (that segment verbatim) alongside the full-chain `example` — propose the remedy for the **culprit**.

**A `Denied by hook` bucket is not friction.** Those commands (`sed -i` on a file, `sed -n 'X,Yp' <file>`, inline Python opening a file, an until+sleep file wait loop, `gh issue|pr` with `$(...)` or a backtick in `--body`/`--comment`/`--title`, a `cd <dir> && <cmd>` chain) never showed a prompt; `hook-auto-approve-bash.py` refused them. They are excluded from the prompted estimate, and the remedy is always the alternative the deny message names (Read, Grep, Edit, `wait-for-pattern.sh`, `--body-file`, or `env -C` / `git -C` / `npm --prefix` for a cd-chain), never an allowlist entry or a new wrapper.

The cd-chain is usually the largest of these buckets, and it is the one most
easily misread as rule friction: the command looks unmatched because its first
token is `cd`, so the instinct is to widen the allowlist. No allow rule can fix
it — the hook denies it before matching runs. The remedy is to rewrite the
command as one command.

If the project runs a command-**rewriting** PreToolUse hook (RTK's, say) and you have confirmed it answers `allow` for the prefixed form, pass `--rewrite-prefix rtk` to stop counting those as friction. It is off by default on purpose: the transcript records the command the model emitted, not the hook's rewrite, so a prefixed command there is one the model typed itself and is real friction.

**The rule: a pattern seen in >= 2 sessions is a candidate for enforcement, not documentation.** Per the code-review rule ("a convention violated more than once is a hook, not a docs line"), for each pattern the report flags as recurring (`sessions >= 2`), propose ONE concrete remedy in the retro summary:

- **Allowlist rule** — a missing `Bash(cmd *)` entry that would cover the pattern outright (safe, read-only, or already-reviewed commands)
- **`bin/` wrapper script** — for compound commands (`&&`, `;`, `|` chains) that keep defeating first-token matching; wrap the sequence so permissions match on the wrapper path instead
- **Hook change** — for patterns already handled case-by-case by `hook-auto-approve-bash.py` logic elsewhere, extend that hook instead of adding narrow allowlist entries

If the report finds no recurring patterns (all counts are 1, or `patterns` is empty), say so — do not invent a remedy for single-occurrence noise.

For one-off, low-risk **read-only** allowlist gaps that don't recur, mention the built-in `/fewer-permission-prompts` skill as the quick path — it scans transcripts and proposes a prioritized allowlist addition directly, without going through a full retro.

## Phase 2: Classify Each Finding

Assign each finding to exactly one category:

| Category | Output | Where it goes |
|----------|--------|---------------|
| Project procedure | Section in project CLAUDE.md under `## Learned Procedures` | Project repo only |
| Architectural decision | Section in project CLAUDE.md under `## Design Decisions` | Project repo only |
| Utility script | Executable script in project `scripts/` directory | Project repo only |
| Project pattern | Section in project CLAUDE.md under `## Project Patterns` | Project repo only |
| Environment/config note | Section in project CLAUDE.md under `## Environment Notes` | Project repo only |
| Claude Code tool behaviour | Memory file in `~/.claude/projects/*/memory/` | Memory only |
| Toolkit candidate | All of the above PLUS a GitHub issue | Project repo + toolkit repo issue |

**Default is always project-local.** A finding is a toolkit candidate ONLY if it meets ALL of these criteria:
- It is not tied to a specific project's URLs, endpoints, or data model
- The underlying pattern (not the specific implementation) would be useful in at least one other project
- It can be parameterised (base URL, credentials source, etc.)

**Claude Code tool behaviour** includes: Bash permission workarounds, native tool quirks, permission patterns, sandbox limitations, tool output handling. These are NOT project-specific and belong in memory regardless of whether `docs/development/` exists.

## Phase 2b: Determine Output Destination

Before generating output, detect where operational findings should be written:

**Check:** Does `docs/development/` exist in the project root (on the issue-branch route: the route's worktree)?

**If `docs/development/` EXISTS:**
- Project-specific operational findings (procedures, patterns, troubleshooting) → `docs/development/`
- Claude Code tool behaviour → memory (always)
- CLAUDE.md additions → still go to CLAUDE.md (architectural decisions, environment notes)
- After creating a new file in `docs/development/`, update the project's root CLAUDE.md "Operational Guidelines" section with a link to the new file

**If `docs/development/` does NOT exist:**
- All findings → memory (current behaviour, unchanged)
- CLAUDE.md additions → still go to CLAUDE.md

## Phase 3: Generate Output

### For CLAUDE.md additions

Read the project's CLAUDE.md first. Append findings under the appropriate section (`## Learned Procedures`, `## Design Decisions`, `## Project Patterns`, or `## Environment Notes`). Create the section if it does not exist. Format as a concise procedure with DO and DO NOT bullets. Reference any created scripts.

Before adding, check if a similar procedure already exists — update it rather than creating a duplicate.

### For utility scripts

Create in the project's `scripts/` directory. Requirements:
- Self-contained and executable (`chmod +x`)
- Usage comment at the top
- Credentials from environment variables or .env, never hardcoded
- Error handling with clear messages
- Referenced from CLAUDE.md

### Consolidation gate: run this BEFORE proposing any new document

Mandatory, for every finding that would get its own document, in `docs/development/`
or in memory. No exceptions for "this one is clearly new".

```bash
~/.claude/bin/claude-md-index-report.sh
```

The report gives three things: the line count of the always-loaded `CLAUDE.md` set,
every index entry in it, and every existing doc with its subject on one line. It warns
above a fixed line threshold and never blocks; the judgement below is yours, not the
script's.

Read the candidate list and answer, in the summary, out loud:

**Which existing document describes the same mechanism as this finding?** Name it, or
state that you read the list and none did.

The list is complete rather than keyword-matched, and that is the point: the document
you are looking for probably states the same lesson in different words, about a
different incident. "A test that was already green on the old code proves nothing" and
"the fix was verified against a suite that never covered the path" are one mechanism
and one document. Grep would have called them unrelated.

**The default outcome when a mechanism already has a document is: fold into it.** No
new file and **no new index line**. But folding in is not appending: every agent that
follows the index link pays for the whole doc. Decide what the finding adds:

- **A new detection, a new remedy, or a counterexample** (the documented advice was
  wrong or incomplete): append it, two or three lines, with its issue/PR number.
- **Anything else** (same mechanism, symptom and fix seen again): add the issue/PR
  number to the entry's `Also:` line (or `Seen again` line), creating that one line if
  missing. Nothing more; the incident detail stays in the PR the number points to.
  Writing a recurrence out again is how a three-line entry grows to twenty-five.

**A proposal for a new document must carry a justification.** State which candidates you
examined and why none of them fit: a different mechanism, not merely a different
incident. A proposal without that justification is not ready; go back to the list.

Above the threshold the report says so, and then consolidation is the expected
answer. Adding an entry there needs the justification above *plus* a reason the index
should grow despite already being over budget.

### Byte budget per document

The index budget says nothing about the docs behind it, so each doc has its own,
checked before and after writing (`<memory-dir>` for memory topic files):

```bash
~/.claude/bin/doc-budget-check.sh docs/ [<memory-dir>]
```

Warn above ~15 KB, fail (exit 1) above ~25 KB, `archive/` skipped, deliberate
exceptions in `<repo>/.claude/doc-budget-exceptions`; `--help` has the rest.

**Over budget means split, not append.** If the target doc is over the warn size or
would cross it, propose splitting it by theme (each part indexed on its own line, the
old doc removed or reduced to a pointer). A doc over the fail size is not ready to
commit. A new exception-list entry needs a stated reason, like a new document.

### Parallel retro branches: check before writing (PR route)

Parallel retros that each append the same finding to the same doc leave three copies
after merge. On the PR route, before writing, list the open retro work (the
issue-branch route skips this: its commits ride along with one feature PR, and
review sees them there):

```bash
~/.claude/bin/gh-save.sh /tmp/<project>-retro-prs.json pr list --search "head:retro-" --state open --json number,headRefName,files
git branch -r --list 'origin/retro-*'
```

For a branch without a PR, `git diff --name-only origin/<base>...origin/<branch>`. If
one already changes your target doc, read its version and join it instead of writing a
parallel copy: the apply step in Phase 4 then runs `retro-pr.sh prepare` with
`--join <branch>`. Name it in the summary.

### For docs/development/ files (when directory exists)

Write operational findings to `docs/development/` using the project's existing structure:
- Troubleshooting procedures → `docs/development/troubleshooting/<topic>.md`
- Development patterns → `docs/development/<topic>.md`
- Backend-specific patterns → `docs/development/backend/<topic>.md`
- Frontend-specific patterns → `docs/development/frontend/<topic>.md`

Format: concise markdown with a `# Title`, a short explanation of **why** this matters, and a **How to apply** section. Match the style of existing files in the directory.

After creating a new file, add a reference to the project's root CLAUDE.md under the "Operational Guidelines" section (or equivalent docs index).

**Index-entry norm — the index is a lookup table, not a summary.** The root CLAUDE.md is
loaded on every single session, so every character in it is paid for whether or not the
doc turns out to be relevant. Entries must be:

- **One doc per line**, as a list item: `- [topic-name](docs/development/topic-name.md) — hint (#issue)`
- **Hint only when the filename does not already carry it**, and then at most 100
  characters. The hint exists to close the gap between what the name says and what you
  need in order to decide whether to open the doc. When the name already says it
  (`docker-restart`), the name *is* the hint and adding one just repeats it. When two
  docs look alike by name, the hint is what tells them apart.
- **Never appended to an existing entry's line.** Adding a clause to the neighbouring
  entry is what turns a scannable index into an unreadable 2 kB paragraph. New finding,
  new line.

If the explanation does not fit in the hint, it belongs in the doc. The doc is only read
when relevant, so it may be longer than the hint, but it is not unbounded: it has the
byte budget above, and past that it is split by theme. The index is read always.

Before adding an entry, check the section for a doc that already covers the topic and
update that entry instead of adding a near-duplicate. The consolidation gate above is
how that check is actually performed: the report's candidate list is the complete set
to check against, so the answer does not depend on remembering what is already there.
Never let the section exceed a scannable size. If a section passes roughly 15 entries,
propose splitting it by subtopic rather than growing the list.

**Index each doc in exactly one place.** A project may also have scoped CLAUDE.md files
(`frontend/CLAUDE.md`, `backend/app/CLAUDE.md`). Those load on demand — reading any file
under `frontend/` pulls in `frontend/CLAUDE.md`, and a backend session never pays for it.
So before adding an entry to the root index, check the scoped files too: a doc listed
there must NOT be repeated in the root. Checking only the root is how a doc ends up
indexed twice. The report lists the scoped files and their entries in a separate
section, under "already indexed here", so this no longer needs a manual grep.

Two caveats before moving entries out of the root to buy that saving. The trigger is a
**Read** on a path inside the tree — directory listings and content searches do not fire
it. And the mechanism is anchored to the session working directory, so it does **not**
fire in a sibling git worktree at all; entries moved out of the root are simply absent
there. Verify with `/context` (see "Memory files") rather than assuming either way.

If a relevant file already exists in `docs/development/`, update it rather than creating a duplicate.

### For auto-memory updates (Claude Code tool behaviour OR fallback)

Write to the project's auto-memory directory (`~/.claude/projects/*/memory/`) when:
1. The finding is about Claude Code tool behaviour (permissions, Bash workarounds, native tool quirks) — **always**, regardless of `docs/development/` existence
2. `docs/development/` does NOT exist — **all** findings go here as fallback

`MEMORY.md` is always loaded into context, so it is the same index problem as the root
CLAUDE.md and the consolidation gate applies here too: run the report, name the existing
topic file that covers the mechanism, and fold into it by the same rule (append only a
new detection, remedy or counterexample; otherwise add the number to its `Also:` line).
Topic files have the same byte budget.

Steps:
- Create topic-specific files for detailed findings (e.g. `auth-patterns.md`, `deployment-notes.md`, `debugging-db.md`)
- Add a one-line link in `MEMORY.md` pointing to the topic file (e.g. `- See [auth-patterns.md](auth-patterns.md) for session auth flow`)
- Keep `MEMORY.md` entries brief — it has a 200-line limit and is always loaded into context
- If a relevant topic file already exists, fold into it rather than creating a new one. That is the default outcome, not the exception

### For toolkit candidates

**The toolkit repo is PUBLIC. Strip project-identifying context before anything goes there.**

This applies to every artefact that lands in the toolkit — `rules/`,
`skills/`, `claude-md/`, and just as much to **every text you publish against that repo:
issue bodies, issue and PR comments, PR bodies and commit messages**. The project-local
version keeps the full story; the toolkit version gets the generalised lesson.

Remove: project names, client/person names, product URLs and hostnames, the project's
own script, file and directory names, and internal issue/PR numbers from other repos. Keep: the lesson, the reasoning, and any number that
is load-bearing for the lesson (pool sizes, timeouts) — without the attribution.

Write "a FastAPI project shipped dozens of async-def routes holding a sync Session",
not the named-project version. Say "measured in a project repo (2026-05-12)", not
"measured in <Project> #<nr>".

Two traps worth knowing:

- An issue number from another project renders as a link to *this* repo's issue with
  that number — a leak and a wrong reference at once.
- `gh issue edit` does NOT clean up a body that was already published: GitHub keeps the
  previous version in the "edited" menu. Fixing a leak means `gh issue delete` +
  recreate, `gh pr close --delete-branch`, and rewriting the commit message if it
  carried the context too. An edited comment keeps its history the same way; fixing
  it means deleting the comment.

Scan every body and comment before publishing, not after. Fill the pattern from this
session, not from memory: the project's directory and repo name, client names, the
hostnames and domains that came up, and the names of the project scripts and files the
finding is about:

```bash
grep -oiE "<project>|<repo-owner>|<client>|<product-domain>|<project-script-or-file>|#[0-9]+" <body-file>
```

Every hit must be either gone or a deliberate reference: an `#N` is only allowed when
it is an issue or PR in the toolkit repo itself.

Then do everything above for the project-local version, and ALSO, for a candidate
Phase 3b classified as **new** (or as a recurrence of a closed issue), create a GitHub
issue in the toolkit repo after confirmation. Write the body with the Write tool to
`/tmp/<project>-toolkit-issue-<slug>.md`, run the scan above on it, then:

```bash
gh issue create --repo <owner>/<repo> --title "<area>: <one-line description>" --body-file /tmp/<project>-toolkit-issue-<slug>.md
```

The body contains:
- **Problem**: the pattern it solves (generic, not project-specific)
- **Who benefits**: which kinds of projects
- **Sketch**: what the generalised version would look like (parameterised script, hook change, or skill SKILL.md outline)
- **Tests**: how the change would be verified
- **Follow-up**: one generic line saying a source project keeps a local version to
  replace once this issue is merged. Never name that project, its scripts or its files.
- For a recurrence: a reference to the closed issue and what still happens

Never write a local proposal file instead: a file on one machine is invisible to
every other machine and to the duplicate check in Phase 3b.

Once the issue exists, leave the follow-up where its details belong: in the source
project, next to the local version (its CLAUDE.md entry, or the doc that references
the script), add

```markdown
> Replace with the toolkit version once toolkit issue <owner>/<repo>#N is merged.
```

This note names the local script or procedure; the toolkit issue does not. The
toolkit side is ordinary issue work (`/implement <N>` in the toolkit repo). After
that PR merges, act on the note: replace the local script with a thin wrapper around
the toolkit version (or delete it), point the CLAUDE.md entry at the toolkit version,
and remove the note.

## Phase 3b: Check Existing Toolkit Issues

Mandatory for every toolkit candidate and every permission-friction remedy, before
anything is proposed. The same idea is often already filed: a retro that proposes
four hook changes which all exist as open issues has produced only duplicates.

Find the toolkit repo root with `~/.claude/bin/toolkit-root.sh` (the parent
directory of the resolved `~/.claude/skills` symlink). If it fails, or there is
no `<toolkit-root>/docs/escalation-list.md` under the root it prints (a plain
`~/.claude/skills` directory gives `~/.claude`; check with the Read tool, not
`test -L` or `readlink`, which prompt), ask the user for the toolkit repo path; auto mode asks nothing and
lists each toolkit candidate as a proposal labelled `toolkit root unknown`.
Then read its GitHub slug from the remote:

```bash
git -C <toolkit-repo-root> remote get-url origin
```

The URL is `git@github.com:<owner>/<repo>.git` or `https://github.com/<owner>/<repo>.git`;
`<owner>/<repo>` without `.git` is what `--repo` takes below.

Fetch all issues, **open and closed**, once, and filter locally. One listing is
cheaper than a search per candidate and catches issues that phrase the topic
differently:

```bash
~/.claude/bin/gh-save.sh /tmp/<project>-toolkit-issues-retro.json issue list --repo <owner>/<repo> --state all --limit 1000 --json number,title,state,body
```

Read the file and match each candidate on its key terms (script name, hook name,
the construct involved). Classify each one:

- **new**: no matching issue. Propose creating one (see "For toolkit candidates").
- **existing open (#N)**: name the issue. Propose a comment only if this retro adds
  new evidence (a fresh measurement, a new failure shape); otherwise propose nothing.
  After confirmation, write the comment to `/tmp/<project>-toolkit-comment-<N>.md`, run
  the public-repo scan from "For toolkit candidates" on it, then
  `gh issue comment <N> --repo <owner>/<repo> --body-file <file>`.
- **existing closed (#N)**: name it and check whether the fix landed and the pattern
  still recurs. A recurrence is a regression or an incomplete fix: propose a new
  issue that references the closed one.

## Phase 4: Present Summary and Confirm

Group output into sections:

```
## Session Retro Summary

Route: issue-branch <branch> in <worktree> | pr (<reason from route's stderr>)

### Consolidation check
- Always-loaded CLAUDE.md: <before> → <after> lines (net <+N / +0>), <N> index entries
- Candidates examined: <doc-a>, <doc-b>, <doc-c> (<N> total in the report)
- Folded into existing docs: <doc> ← <finding> (appended: new detection / remedy / counterexample | number added to `Also:`)
- New documents proposed: <doc>; none of <candidates> fit because <reason>
- Bytes per touched doc: <doc>: <before> → <after> (<+N>), ... ; total <+N> bytes
- Over budget: <doc> (<size>) → split into <doc-x>, <doc-y> | none
- Parallel retro branches touching the same docs (PR route): <branch / PR #N, joined> | none

### Project artefacts
- CLAUDE.md: added/updated <section> with <description>
- docs/development/<file>.md: <what was captured> (if docs/development/ exists)
- scripts/<name>.sh: <what it does>
- memory/<topic>.md: <what was captured> (tool behaviour or fallback only)

### Toolkit candidates (if any)
- <name>: <one-line description> [new → create issue + follow-up note in <project file> | existing open #N (comment: <new evidence> / none) | existing closed #N → new issue referencing it]

### Permission friction (if any recurring patterns found)
- <pattern>: seen in N sessions → proposed remedy (allowlist rule / bin/ wrapper / hook change)
  [new | existing open #N | existing closed #N]
```

Every toolkit candidate and friction remedy carries its Phase 3b label, so "already
filed as #N" is visible before confirmation.

The consolidation section is not optional and `net +0` is the good outcome, not a sign
the retro found nothing. A retro that folded three findings into existing documents and
grew the always-loaded set by nothing captured exactly as much as one that added three
files, and costs nothing in every future session.

`net +0` counts bytes too: three recurrences as issue numbers on `Also:` lines are a few
dozen bytes, written out as incidents they are kilobytes, and the file count calls both
`+0`. Report the byte delta of every touched doc (`wc -c` before and after).

Get the before-numbers by running the report (and `doc-budget-check.sh`) before making
changes and the after-numbers by running them again afterwards. If "New documents proposed" is non-empty, each line must
name the candidates that were examined and why they did not fit: a different mechanism,
not just a different incident.

**Make no change before the confirmation below.** Auto mode asks nothing: it
applies what [Auto mode](#auto-mode) allows and lists the rest as proposals.

### Confirm per artefact group

Ask with `AskUserQuestion`, not by waiting for free text: one question per artefact
group that has proposals, all in one call. A group without proposals is not asked.

| Group | Covers | Options, recommended first |
|---|---|---|
| Memory files | memory topic files, `MEMORY.md` | Apply all (Recommended) / Choose per item / Skip |
| Project docs | CLAUDE.md, `docs/development/`, `scripts/` | Commit on `<branch>` (Recommended, issue-branch route) or Apply all as PR (Recommended, PR route) / Choose per item / Skip |
| Toolkit issues and comments | issues and comments from Phase 3b | Create all / Choose per item / Skip |

"Choose per item" is offered only for a group with 2 or more proposals: for a single
proposal, "Apply all" and "Skip" already decide it. Each option's description says what it will do in this retro ("write 2 memory files,
update `MEMORY.md`"), so the question stands on its own without the summary in view.
The free-text "Other" answer stays available on every question: read it as a
correction for that group ("apply, but leave out the line about X"), apply it, and ask
again only when it is ambiguous.

**Choose per item** gets a follow-up call per group that chose it, one group after the
other: `multiSelect` questions whose options are that group's proposals, one-line
label each, and the user ticks the ones to apply. A question holds 2 to 4 options and
a call at most 4 questions, so split the group into as few chunks as fit 4 options,
sized as evenly as possible (5 items: 3 + 2, never 4 + 1), with headers like
`Memory 1/2`; up to 16 items per call. Name any items beyond 16 in the last
question's text; they are applied only when the "Other" answer names them. **An item
that is not ticked is not applied**: an empty answer never means "apply".

### Apply, fixed per group

Only what was approved, in this order:

**Memory files.** Write them directly with Write/Edit. Memory is not a git repository:
no branch, no commit.

**Toolkit issues and comments.** As in "For toolkit candidates" and Phase 3b, each
body scanned before it is published. They come before the project docs because a new
issue's follow-up note ("Replace with the toolkit version once toolkit issue
<owner>/<repo>#N is merged") needs its number and is written into the project docs
below, in the same PR. When the project docs group was skipped, list each note with
its target file in the final report instead; never write it in the current tree.

**Project docs.** Never committed on a base or protected branch, and never in the
live toolkit checkout. Where they go is the [route](#route)'s answer.

#### Issue-branch route

The retro commits on the issue branch in the route's `WORKTREE:`, and the commit
reaches review with the feature PR. No `retro-pr.sh prepare`/`publish`, no PR of
its own.

1. **The tree must take a commit of only this retro's files.** Nothing may be
   staged (`git -C <worktree> diff --cached --quiet` exits 0) and no target file may
   have uncommitted changes (`git -C <worktree> status --porcelain -- <paths>` prints
   nothing): `git-commit.sh` commits what is staged, and `git add` on a dirty file
   sweeps someone's unfinished work into the retro commit. Otherwise: interactive,
   say so and ask whether to take the PR route instead; auto, list the project docs
   as proposals.
2. Before writing, take the before-numbers there:
   `~/.claude/bin/claude-md-index-report.sh <worktree>` and
   `~/.claude/bin/doc-budget-check.sh --repo <worktree> <worktree>/docs/`. Apply the
   approved changes, plus the follow-up note of each toolkit issue created above,
   with absolute paths under `<worktree>`, then run both again for the
   after-numbers.
3. `git -C <worktree> add <paths>`, then in a call of its own
   `~/.claude/bin/git-commit.sh --repo <worktree> --file
   /tmp/<project>-retro-commit-msg-<N>.txt` with the message format below
   (`<N>` the route's `ISSUE:`). The `retro:` prefix is what the `## Retro` section
   below collects.
4. **An open PR on the branch** (D9):
   `~/.claude/bin/gh-save.sh /tmp/<project>-retro-pr-<N>.json pr list --head <branch> --state open --json number,body`.
   - None (the retro after `/refine`): done. The commit waits on the branch;
     `/implement` opens the PR with it, and its Phase 4 builds the `## Retro`
     section from it.
   - One: push in a call of its own, `git -C <worktree> push origin <branch>`, then
     rewrite the PR body's `## Retro` section: write the whole body to
     `/tmp/<project>-retro-pr-body-<N>.md` and
     `gh pr edit <pr> --body-file /tmp/<project>-retro-pr-body-<N>.md`. A push that
     is rejected (the branch moved on origin) is reported, never forced.

**The `## Retro` section** is one section of the feature PR's body, rewritten as a
whole on every retro so it never goes stale. It replaces an existing `## Retro`
section (up to the next `## ` heading or the end), or is appended at the end; the
rest of the body stays exactly as it was. It holds:

```markdown
## Retro

Retro commits on this branch:
- <short sha> retro: capture <description>

Docs touched: <path>, <path>

Proposals (not applied, need a human):
- <artefact>: <why it was not applied>
```

The commits are `git -C <worktree> log --format='%h %s' --grep '^retro:' origin/<base>..HEAD`
(`<base>` the PR's `baseRefName`), the docs the union of their files, and the
proposals those of every retro on the branch: the ones in this retro, plus the
`Proposals:` lines of earlier retro commits. `Proposals` reads `none` when empty.

#### PR route

Always through `retro-pr.sh` (`--help` for exit codes), in three steps:

1. `~/.claude/bin/retro-pr.sh --repo <project-root> prepare <slug>`, with
   `--join <retro-branch>` when the parallel-branch check found one touching the same
   doc. Take `WORKTREE:`, `BRANCH:` and `BASE:` from its output. The base is
   `origin/develop` when it exists, otherwise the origin default branch, whatever is
   checked out. Exit 1: show its stderr to the user and stop this group; never fall
   back to writing in the current tree.
2. The worktree holds the base branch's version of each doc, which can differ from
   the checked-out one the proposals were drafted against. Before writing, take the
   before-numbers there: `~/.claude/bin/claude-md-index-report.sh <worktree>` and
   `~/.claude/bin/doc-budget-check.sh <worktree>/docs/`. Read each target file in the
   worktree and apply the approved change, plus the follow-up note of each toolkit
   issue created above, to that version; when it does not fit
   (section missing, text changed), say so and ask before adapting it. Write with
   absolute paths only, then run both commands again for the after-numbers. The
   numbers in the PR body are these, not the Phase 4 estimate. (Memory files are
   checked with `doc-budget-check.sh <memory-dir>` where they are written.) Then
   `git -C <worktree> add <paths>` and, in a call of its own so the trailer hook
   applies, `~/.claude/bin/git-commit.sh --repo <worktree> --file
   /tmp/<project>-retro-commit-msg-<slug>.txt` with the message format below.
3. Write the PR body (artefacts and the consolidation section of the summary) to
   `/tmp/<project>-retro-pr-body-<slug>.md`, then
   `~/.claude/bin/retro-pr.sh publish <worktree> --title "retro: capture <brief description>" --body-file <that file>`.
   It pushes, opens the PR to the base without merging, and removes the worktree; the
   branch stays on origin. Report its `PR_URL:`. A joined branch with an open PR gets
   that PR back, with its title and body replaced by yours: read the open PR's body
   first and write one that covers the whole branch.

Commit message format:

```
retro: capture <brief description>

Artefacts:
- <list of files created/modified>

Proposals:
- <artefact>: <why it was not applied>
```

`Proposals:` only in auto mode, and only when it has entries: it carries them to the
`## Retro` section of a PR that does not exist yet.

Nothing this skill publishes (PR bodies, issue bodies, comments, commit messages)
contains an em-dash. Check each file before it goes out: `grep -n "—" <file>` must
find nothing.

## Auto mode

`/retro <N> auto` runs the same phases without a human in the loop: the unattended
runs of `/refine`, `/implement` and `/queue-run` end with it (#422, D1). Nothing
waits on an answer, and nothing that needs a human is decided (D8): it is skipped
and listed as a proposal.

**Phase 4 asks nothing.** Per group:

| Group | Auto mode |
|---|---|
| Memory files | Applied (D2), with the consolidation gate and byte budget as usual |
| Project docs | Applied on the issue-branch route only. On the PR route, or when the issue-branch tree fails its precondition: proposals, never a `retro-pr.sh` PR |
| Toolkit issues and comments | Never created or posted (D2): proposals, each with its Phase 3b label |

**Also skipped, per artefact**, and listed as a proposal:

- **An escalation category.** Read the categories in
  `<toolkit-root>/docs/escalation-list.md` (`<toolkit-root>` as in Phase 3b,
  printed by `~/.claude/bin/toolkit-root.sh`; auto mode never asks for the path).
  When the list cannot be read, apply nothing: every artefact is a proposal
  with the reason `escalation list unreadable at <path>`. An artefact that falls
  in one is a question for a human, not for this run: a change to `rules/` or
  `claude-md/` (global behaviour), to an allowlist or approving hook (widening
  permissions), project names or paths headed for the public toolkit repo (leakage),
  a renamed or removed script or changed arguments (interface), or one that
  contradicts an active `(HIL)` decision of the issue (category 5).
- **Over the byte budget.** After writing a doc, run
  `~/.claude/bin/doc-budget-check.sh --repo <root> <file>` (`<memory-dir>` for a
  memory file). Exit 1 (over the fail size): undo your own edit to that file with
  Edit, restoring the text you read before, and list it. Splitting a doc is a
  decision for a human.

**Report** instead of the confirmation:

```
## Auto retro: #<N>

Route: issue-branch <branch> in <worktree> | pr (<reason>)
Applied:
- memory/<topic>.md: <what>
- <doc>: <what> (commit <short sha>, pushed | waiting for the PR)
Proposals (not applied, need a human):
- <artefact>: <category / budget / PR route / toolkit issue [new | existing open #N | existing closed #N]>
```

The consolidation check stays in the report. The proposals also go in the retro
commit message (`Proposals:`) and, when the branch has an open PR, in its `## Retro`
section, so a reviewer sees them without the session; with proposals but nothing
to commit, step 4 of the issue-branch route still rewrites that section. A retro
with no proposals and nothing applied says so in one line.

**Outside an issue branch** (no `<N>`, or the route answers `pr`), auto mode writes
memory only and lists project docs as proposals (D8). Without `<N>` there is no PR
body to carry them: the report is their only place.

## Rules

- Never store credentials or secrets. Always reference environment variables.
- Prefer updating existing procedures over creating duplicates. Check CLAUDE.md and `docs/development/` first.
- Run `~/.claude/bin/claude-md-index-report.sh` before proposing any new document, and name the candidates examined in the summary. Folding into the document that already describes the mechanism is the default; a new document needs a stated reason why none fit.
- Fold in via the `Also:` line; append only a new detection, remedy or counterexample. Over the byte budget (`doc-budget-check.sh`), split by theme. On the PR route, join an open `retro-*` branch that touches the same doc.
- The always-loaded `CLAUDE.md` set is paid for in every session and every sub-agent. Report its net line growth and the byte delta of every touched doc in the summary; `+0` is a good retro, not an empty one.
- Confirm per artefact group with `AskUserQuestion`; an item the user did not approve is not applied. Auto mode applies only what it may and lists the rest as proposals.
- Project docs follow `retro-pr.sh route`: on the issue-branch route a `retro:` commit on the issue branch (pushed, and the PR's `## Retro` section rewritten, when the branch has an open PR); on the PR route `retro-pr.sh` (prepare, commit in the worktree, publish), never a commit on the checked-out branch. Never a commit on a base or protected branch, never a merge.
- Keep procedures concise. Future sessions need to scan them quickly.
- If the session had no knowledge worth capturing, say so. Do not invent artefacts.
- For design decisions, capture the reasoning and the alternatives considered — not just the final choice.
- Search the toolkit repo's open and closed issues before proposing any toolkit candidate or friction remedy (Phase 3b). A duplicate issue is noise, not capture.
- When in doubt about toolkit candidacy, keep it project-local. File a toolkit issue later, once the pattern recurs.
- Claude Code tool behaviour (permissions, Bash patterns, sandbox workarounds) ALWAYS goes to memory, never to `docs/development/`.
- The toolkit repo is public: never put project names, client names, product URLs, project script or file names, or other repos' issue/PR numbers in toolkit files, issues, comments, PRs or commit messages. Generalise the lesson, drop the attribution.
