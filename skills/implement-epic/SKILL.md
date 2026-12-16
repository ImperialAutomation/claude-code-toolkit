---
name: implement-epic
description: Automatically implement all sub-issues of an epic in dependency order
argument-hint: <parent-issue> [worktree]
user-invocable: true
---

# Implement Epic

Automatically implement all sub-issues of a parent epic in dependency order. Each sub-issue is implemented by a **sub-agent with its own context window**, keeping the main session lightweight for orchestration.

## Input

The user provides a parent issue number, optionally followed by a worktree hint: `$ARGUMENTS`

This skill runs autonomously — no confirmation stops between sub-issues.

## Worktree

The whole epic runs in ONE worktree, written here as `<worktree>`. Resolve it in
Phase 0, right after reading the parent issue and before anything else, and pass
it to every sub-agent.

**Why this is explicit rather than assumed:** your working directory resets
between every Bash call, and so do exported variables. Nothing carries the target
path from one command to the next except this instruction, so a bare `git` or a
repo-relative path silently acts on the directory the session started in. In an
epic the blast radius is larger than elsewhere: the orchestrator and every
sub-agent would each fall back to that same start directory, and a commit can
land on another session's branch with that session's staged files, exit 0.

### Resolving it

```bash
~/.claude/bin/git-resolve-worktree.sh --issue <N> --create <slug> <hint-if-given>
```

`<N>` is the parent issue number, the first word of `$ARGUMENTS`. `<slug>` is the
short kebab-case summary of its title that the feature branch will carry
(`issue-<N>-<slug>`), which is why the parent issue is read before this call.

The hint is the second word of `$ARGUMENTS`, if given. It may be the exact name
of a worktree (an exact name always wins over a longer sibling, so `<repo>` means
the main tree, not `<repo>-dev1`), any unique substring of its path, or an
absolute path.

`--issue` is tried when no hint resolves it: it finds the worktree already on
branch `issue-$ARGUMENTS-*`, which is how a resumed epic is picked up without
typing a path. On new work that branch does not exist yet — that is normal, and
the script then reports the current worktree, exactly as with no arguments at
all. Single-worktree projects therefore never notice this skill has a worktree
concept.

`--create` matters in one repository only: the toolkit checkout that
`~/.claude/bin` points into, whose branch is live in every session. When the
answer would be that tree, the script answers with the sibling worktree
`../<repo>-<N>` instead, creating it on `issue-<N>-<slug>` from `origin/<base>`
or reusing it when it exists. Everywhere else `--create` changes nothing.

One absolute path on stdout and exit 0, or nothing on stdout and exit non-zero.
Non-zero means the user's own hint was wrong or ambiguous, or `--create` could
not make the sibling; either way its stderr says which. **Then stop and show
them its stderr** — it lists the candidates with their branches. Never pick one
yourself; an autonomous run is exactly where an unnoticed wrong guess does the
most damage before anyone looks.

Report the resolved path before the first commit: `Working in: <worktree> [branch]`.

### Rules that follow from it

- **git** — always `git -C <worktree> ...`, never a bare `git`
- **commits** — always `~/.claude/bin/git-commit.sh --repo <worktree> ...`
- **Read / Edit / Write / Glob / Grep** — absolute paths under `<worktree>` only
- **project scripts** — `<worktree>/bin/<script>`, not `bin/<script>`;
  `~/.claude/bin/` scripts are shared and need no prefix
- **sub-agents** — every prompt states `<worktree>` and the cwd-reset warning; a
  sub-agent has its own context and inherits none of this

All sub-agents share this one worktree, which is why they are spawned one at a
time (see "Same-wave issues share one working tree"). Giving each its own
worktree is a different design, noted there as an alternative — not what
`<worktree>` means here.

### Test containers

A long-lived test container usually bind-mounts the **main** worktree. Running
tests through it from a linked worktree tests the wrong source and can write
files back into a tree nobody is working in. Prefer the project's isolated runner
where one exists; otherwise record which tree the tests ran against.

**HARD BOUNDARIES — NEVER cross these:**
- NEVER merge PRs into `develop` or `main` — those merges are always done by the user
- NEVER close the parent issue (closing happens automatically when the tracking PR is merged)
- Sub-issue PRs into the **feature branch** may be merged freely by sub-agents

## Architecture

```
Main session (orchestrator):
├── Phase 0: Setup — parse epic, determine waves, create feature branch + tracking PR
├── Wave 1 (⚠️ ONE issue in flight at a time — see "Same-wave issues share one working tree" below):
│   ├── Classify issue #A → "implement" or "audit"
│   ├── Spawn background agent (run_in_background: true) — do NOT spawn issue #B
│   │   until #A has fully finished (merged/failed/skipped), even though both
│   │   are in the same wave and `run_in_background: true` makes it *possible*
│   │   to fire both at once
│   ├── Wait for the next milestone(s) in /tmp/<project>-epic-progress-<N>.txt
│   │   (wait-for-pattern.sh) and report phase + test results to the user;
│   │   after the last milestone, end the turn and wait for the hand-back
│   ├── On hand-back: parse result (SUCCESS/AUDIT_COMPLETE/FAILED)
│   │   — if neither a hand-back NOR a progress-file update arrives for an
│   │   extended period, treat this as a possible silent death: see
│   │   "Sub-agent Liveness & Recovery" below BEFORE re-spawning
│   ├── Handle results: update tracking PR
│   └── (repeat for all issues in wave, ONE AT A TIME)
├── Wave 2-N: same pattern
└── Phase Final: Verification (ALL via sub-agents)
    ├── Agent: Validation & Test Suite
    ├── Agent: Runtime & Smoke Test (containers, API, login)
    ├── Agent: Cross-cutting Auth (conditional)
    ├── Agent: E2E Smoke Test (conditional)
    └── Orchestrator: collect results, sync Closes, show summary
```

The main session NEVER implements code itself. It only:
- Parses the epic and determines execution order
- Spawns background Task agents for each sub-issue
- **Monitors progress via `/tmp/<project>-epic-progress-<N>.txt` and reports to user**
- Receives each sub-agent's hand-back (its final report, followed by a
  task-completion notification) — nothing is polled to learn that an agent finished
- Handles results (success/failure/skip)
- Updates the tracking PR
- Creates bug issues on failure

## Phase 0: Setup

### Step 0: Read parent issue

```bash
~/.claude/bin/gh-save.sh /tmp/<project>-epic-<N>.json issue view <N> --json title,body,labels
```

Use the Read tool to read `/tmp/<project>-epic-<N>.json`. The filename is
per-project because parallel worktrees mean parallel sessions, and a shared
`/tmp` name is overwritten by whichever writes last. Pick the feature branch
`<slug>` from its title. `gh` finds the repository from any of its worktrees, so
this is safe before `<worktree>` is known.

### Step 1: Resolve the worktree

Resolve `<worktree>` as described in the Worktree section above and report it to
the user. Everything below assumes it is settled — do it before reading any
source file or creating any branch.

### Step 2: Parse sub-issues and implementation order

Parse the issue body for:
- **Sub-issues:** Extract issue numbers from the tracking table or checklist
- **Implementation order:** Look for explicit ordering, dependency info, or phase numbers
- **Dependencies:** Which sub-issues depend on others (from "Depends On", "Blocked by" fields)

### Step 3: Determine waves

Group sub-issues into waves based on dependencies:
- **Wave 1:** Issues with no dependencies (can be implemented first)
- **Wave 2:** Issues that only depend on wave 1 issues
- **Wave N:** Issues that only depend on issues in earlier waves

Issues within the same wave are implemented sequentially (each needs the branch state from the previous).

### Step 4: Prepare project context for sub-agents

Copy the project's CLAUDE.md files to a temp location so sub-agents can lazy-load them (avoids embedding 20-30 KB of identical context in every sub-agent prompt):

```bash
~/.claude/bin/epic-prepare-context.sh $ARGUMENTS <worktree>
```

Pass `<worktree>` — without it the script reads the session's start directory and
every sub-agent prompt then points at another tree's CLAUDE.md, which is the
"foreign architecture" failure the script's own docs warn about.

The script prints the destination prefix on stdout — store it as `context_prefix` (e.g. `/tmp/epic-<project>-632-claude`). On stderr it lists which sections it copied and from which source path, because doc layouts differ per project (`backend/CLAUDE.md` vs `backend/app/CLAUDE.md`, `frontend/CLAUDE.md` vs `src/CLAUDE.md`).

**Only list a section in a sub-agent prompt if the script reported copying it.** A missing context file is harmless — the sub-agent reads the repo's CLAUDE.md itself. Pointing an agent at a path that holds nothing, or worse another project's doc, makes it treat foreign architecture as this project's. The prefix is namespaced per project and epic, and stale destinations are cleared on every run, so cross-project contamination cannot occur through this path.

Also read `<worktree>/CLAUDE.md` yourself to extract the **one-line tech stack summary** and **test/validation commands** — store these as `project_summary` (max 5 lines). This small summary goes into every sub-agent prompt; the full CLAUDE.md files are read by the sub-agent on demand.

### Step 5: Check/create feature branch

```bash
git -C <worktree> fetch origin
git -C <worktree> branch -a --list "*issue-$ARGUMENTS*"
```

If the feature branch exists, check it out. Otherwise create it:
```bash
git -C <worktree> checkout -b issue-<N>-<slug>
```

If `<worktree>` was resolved via `--issue`, or created by `--create`, it is
already on that branch: confirm with `git -C <worktree> branch --show-current`
first.

Store the feature branch name as `feature_branch`.

### Step 6: Check/create tracking PR

Find existing tracking PR:
```bash
~/.claude/bin/find-tracking-pr.sh <repo> $ARGUMENTS
```

If no tracking PR exists, create a draft PR against `develop` using the Write tool to write the body to `/tmp/<project>-tracking-pr-body-$ARGUMENTS.md`, then:
```bash
gh pr create --draft --title "<Epic title>" --base develop --body-file /tmp/<project>-tracking-pr-body-$ARGUMENTS.md
```

Store the tracking PR number as `tracking_pr`.

### Step 7: Show overview and start

Display a summary of:
- Total sub-issues and wave structure
- Dependency graph
- Feature branch and tracking PR

Then proceed immediately — no confirmation stop.

## Phase 1-N: Per Wave

Process each wave sequentially. Within each wave, process sub-issues sequentially.

### Same-wave issues share one working tree — never spawn them in parallel

All sub-agents for one epic operate on the **same local clone** (the feature
branch's working directory), even when their target sub-issue is independent
and has no logical dependency on its same-wave sibling. `run_in_background:
true` only means the orchestrator doesn't block waiting for the agent — it
does NOT give that agent an isolated filesystem. Two sub-agents racing
`git checkout -b`, editing the same generated files (`app/models/__init__.py`,
migration sequence numbers), or committing while the tree is mid-checkout by
a sibling WILL corrupt each other's branches. This has happened repeatedly in
practice: a commit landing on the wrong branch, a stray import/column leaking
from one issue's uncommitted edit into another's, an alembic revision number
collision.

**Rule: spawn one sub-agent per wave, wait for it to fully resolve (merged,
failed-and-bug-filed, or explicitly skipped) before spawning the next — even
within the same wave, even when the two issues are logically independent.**
This applies regardless of how many issues the wave logically permits in
parallel; the wave grouping is about *dependency order*, not about spawn
concurrency.

If wall-clock time matters enough to accept the added setup cost, an
alternative is **one git worktree per sub-agent** (`git worktree add
<path> <sub-branch>`) instead of sharing the main clone — each agent then
truly has its own filesystem and parallel spawns are safe. This is more
complex to wire (worktree creation/cleanup, base-branch sync into each
worktree) and is not the default; only reach for it if sequential wall-clock
time is a demonstrated problem for a specific epic.

### Per sub-issue:

#### Step 1: Prepare the feature branch

Before spawning the sub-agent, ensure the feature branch is up to date:

```bash
git -C <worktree> checkout <feature_branch>
git -C <worktree> pull origin <feature_branch>
```

#### Step 1b: Reset the progress file

**Mandatory before every spawn — see "Reset the progress file before every
spawn" below.** Overwrite `/tmp/<project>-epic-progress-<N>.txt` with the Write
tool:

```
PHASE: SPAWNED
SPAWNED_AT: <YYYY-MM-DD HH:MM:SS>
DETAIL: agent for #<N> not started yet
```

#### Step 2: Fetch issue details and classify

```bash
~/.claude/bin/gh-save.sh /tmp/<project>-sub-issue-<N>.json issue view <N> --json title,body,labels
```

Use the Read tool to read `/tmp/<project>-sub-issue-<N>.json`. Store the issue title, body, and labels.

**Classify the issue as `audit` or `implement`:**

An issue is an **audit** issue if ANY of these match:
- Title contains: "review", "audit", "scan", "check", "verify", "assessment"
- Labels include: `security` combined with words like "review" or "audit" in the title
- Body focuses on verification/scanning rather than code changes (checklist of things to check, not things to build)
- The issue explicitly says "no code changes" or "document findings"

An issue is an **implement** issue if it requires writing/changing application code (adding middleware, creating endpoints, modifying configuration, etc.).

**When in doubt:** classify as `implement` — it's better to write code and discover it's an audit than to only audit when code was needed.

#### Step 2b: Detect auth impact

Scan the issue body for auth-related keywords: `status`, `UserStatus`, `role`, `permission`, `auth`, `login`, `PENDING`, `SUSPENDED`, `DELETED`, `BLOCKED`, `INACTIVE`.

If any keywords are found, mark the issue as `auth_impact: true`. This flag is used in Step 3A to inject an additional auth impact check into the sub-agent prompt.

#### Step 3: Spawn sub-agent via Task tool

Use the Task tool with `subagent_type: "general-purpose"` and `run_in_background: true`. The sub-agent gets its own context window and full tool access.

**The prompt depends on the issue classification.**

---

##### Step 3A: Prompt for `implement` issues

```
Implement GitHub issue #<N> for epic #$ARGUMENTS.

## Issue
Title: <title>
Body: <full issue body>

## Project Context
<project_summary — max 5 lines: tech stack, test command, validation command>

Project policies are in these files — read them BEFORE writing code:
- <context_prefix>-root.md (project overview, naming conventions, dev commands)
- <context_prefix>-frontend.md (frontend architecture — read if modifying frontend)
- <context_prefix>-backend.md (backend architecture — read if modifying backend)
List only the sections Phase 0 reported as copied. Read only the files relevant to your issue. Do NOT skip this step.

## Worktree — read before running anything

All work for this issue happens in `<worktree>`. That is NOT necessarily the
directory you start in, and your working directory resets to the start directory
between every Bash call — `cd` cannot fix it once, and exported variables do not
survive either. Every command must carry the path:

- `git -C <worktree> ...` — never a bare `git`
- commits: `~/.claude/bin/git-commit.sh --repo <worktree> "..."`
- Read/Edit/Write/Glob/Grep: absolute paths under `<worktree>` only
- project scripts: `<worktree>/bin/<script>`; `~/.claude/bin/` scripts are shared
  and need no prefix

Getting this wrong is silent: both trees are valid checkouts, so a commit aimed
at the wrong one lands on another session's branch and exits 0.

## Branch Setup
- Worktree: <worktree>
- Feature branch: <feature_branch>
- Create sub-branch: issue-<N>-<description>
- Base your work on the feature branch (already checked out in `<worktree>`)
- If this issue's body references another sub-issue's output (a column, a
  function signature, a shared module) as already existing, verify that
  assumption against the ACTUAL current state of the feature branch
  (`git -C <worktree> log <feature_branch> --oneline`, `Read`/`Grep` the real file) before
  writing code or tests against it — a same-wave sibling's PR may not have
  merged yet even if its issue number is mentioned as a dependency. If the
  referenced thing genuinely isn't there yet, treat it as blocked and report
  that in your FAILED response rather than writing tests that assert a
  not-yet-true state.

## Instructions

1. Create and checkout branch: `git -C <worktree> checkout -b issue-<N>-<description>`
2. Read the codebase: use Glob, Grep, Read on absolute paths under `<worktree>`.
   **For E2E/Playwright tests:** also read the frontend components you are writing selectors for. Never guess heading text, aria-labels, CSS classes, or DOM structure — look them up in the React/Vue/Svelte source. Grep for the component name, read it, and extract the exact strings and attributes you need for locators.
3. Implement the changes following the project policies above
4. Write tests following the Test Quality Policy
5. **Commit and push incrementally — do not save it all for the end.**
   Commit as soon as a coherent block works (endpoint + its tests green → commit;
   component + its tests green → commit). **Push right after your FIRST commit**
   so the work exists remotely even if you die mid-task, and keep pushing after
   each later commit:
   `~/.claude/bin/git-commit.sh --repo <worktree> "concise descriptive message"` then
   `git -C <worktree> push -u origin issue-<N>-<description>`
   Multiple commits in the PR are fine and expected — a tidy single commit is not
   worth the risk. A sub-agent can die silently (no error, no FAILED response),
   and everything not yet pushed is lost; agents that had pushed lost nothing,
   agents that had not lost hours of work. This is the single highest-value habit
   in this prompt.
6. Run ONLY the tests relevant to your changes — NEVER the full test suite.
   - **Runner:** use the project's documented test entry point and its path
     convention (project CLAUDE.md, test docs). A runner that executes inside a
     container usually wants paths relative to its workdir (e.g. `backend/`), and
     an absolute worktree path there fails with `file or directory not found`.
     Only when the project names no entry point, fall back to
     `~/.claude/bin/project-test.sh` with absolute paths under `<worktree>`:
     `~/.claude/bin/project-test.sh <worktree>/tests/unit/test_foo.py <worktree>/tests/unit/test_bar.py -v`
   - **Scope:** name specific test files, never a directory. A directory such as
     `tests/unit/test_api/` can hold 100+ integration-style tests. Aim for a run
     well under a minute; ten or more files usually means the scope is too broad.
   - **Run management:** set `timeout: 300000` (5 minutes) on the test Bash call.
     A timeout means the scope is too broad, not that tests fail: it does not
     count as one of the 3 attempts in step 7. The timed-out run may still be
     going, so never start a new run with the same scope: narrow the scope once,
     or report FAILED.
   - After all sub-issues are merged, Phase Final runs scoped regression tests
     plus a collection check on the feature branch. That is not the full suite,
     so your run here is the only one that exercises your tests in depth.
   - If the project runs tests through a long-lived container, check what it
     bind-mounts first: a container mounting the MAIN worktree tests the wrong
     source when you are in a linked one, and can write files back into a tree
     nobody is working in.
7. If tests fail: fix and retry (up to 3 attempts total)
8. If tests pass:
   - Commit any remaining uncommitted work: `~/.claude/bin/git-commit.sh --repo <worktree> "concise descriptive message"`
   - Write PR body to /tmp/<project>-pr-body-<N>.md using the Write tool, then push + PR + merge in one command:
     `~/.claude/bin/git-push-pr-merge.sh --repo <worktree> --base <feature_branch> --title "<title>" --body-file /tmp/<project>-pr-body-<N>.md`
   - `--repo` is not optional here: this script pushes, opens a PR, and on merge
     runs `checkout` and `branch -D`. Without it those land in the session's
     start directory, which after a merge is destructive to a tree nobody is watching.
   - This script pushes, creates the PR, waits for the CI checks, merges it, and returns to the feature branch automatically
   - The gate **fails closed**: it merges only on positive evidence that every check is green. Expect each sub-PR to take 1-2 minutes longer than a blind merge, and expect blocks where a red branch used to slip through silently — that is the gate working.
   - **If the script exits non-zero with `STATUS: CI_GATE_BLOCKED`:** the PR was left open. Read the `CI_GATE:` line to see why:
     - `FAIL — <check names>` → those checks are red. Investigate (`gh pr checks <PR_NUMBER>`, CI logs), fix at root cause, commit, push to the same branch.
       - **If a named check is red repo-wide for a cause unrelated to your diff** (classically a dependency audit after a new advisory on a pinned package — confirm by checking whether it is red on the base branch too), re-run with `--allow-failing-check "<exact check name>"`. The rest of the gate stays on: pending checks are still waited for and any other red check still blocks. Do NOT reach for `--no-ci-wait` here — it merges on no evidence at all. The merge then prints `CI_GATE: PASS (allowed failing: <names>)`; carry that line into the PR body so the bypass is visible to whoever reads the PR.
     - `TIMEOUT — still pending: <check names>` → checks never finished. Check whether the run is stuck or the queue is slow before retrying.
     - `FAIL — no checks appeared after <N>s` → no check ever registered. Either the workflow file is broken (fix it), or the repo genuinely has no CI — in that case, and only then, re-run with `--no-ci-wait`.
     - `FAIL — unable to verify checks` → `gh` itself failed. Verify auth/rate limits; do not work around it by disabling the gate.
     - Then re-run `~/.claude/bin/git-push-pr-merge.sh` with the same arguments to re-trigger the gate. The script reuses the open PR, so re-running is safe and does not create a duplicate.
     - Up to 3 fix-and-retry attempts; if still blocked, leave the PR open and report the blocker instead of forcing a merge

## Auth Impact Check (only include if auth_impact is true)
This issue changes user status/role/auth fields. BEFORE writing tests:
1. Read `<worktree>/…/auth/dependencies.py` (or the equivalent auth guard file)
2. Check which statuses/roles the guard currently allows
3. Determine: should the NEW status pass the guard or be blocked?
4. Write a test that verifies this explicitly
5. If the new status SHOULD pass but the guard blocks it: note this in the PR body as a required follow-up

## Playwright E2E Test Account Checklist (only for projects using Playwright)
If this issue creates or modifies Playwright E2E tests that require test accounts, ensure ALL THREE files are in sync (all under `<worktree>`):
1. `<worktree>/tests/e2e/fixtures/test-accounts.ts` — TS fixture with key, email, tier, storageState
2. `<worktree>/playwright.config.ts` — project entry with testMatch and storageState path
3. The Python seed script (e.g. `<worktree>/backend/app/scripts/seed_e2e_accounts.py`) — account with matching key, email, tier, and person data
Missing any one of these three causes global-setup to fail with a login error at test runtime.

## HARD BOUNDARIES
- Your PR target is the FEATURE BRANCH (`<feature_branch>`) — NEVER target `main` or `develop`
- NEVER close any issues — that happens automatically when the tracking PR is merged by the user
- Your scope is ONE sub-issue only — do not touch other issues or the tracking PR

## Tool Rules
- Use Glob/Grep/Read instead of Bash equivalents (find, grep, cat, head, tail)
- Use Write/Edit for file creation and modification — not Bash (echo, cat, sed, awk)
- Bash is for: git, gh, npm, docker, and `~/.claude/bin/` scripts only

## Progress Reporting

Write your current phase to `/tmp/<project>-epic-progress-<N>.txt` using the Write tool at each milestone.
Format (one line per field, only PHASE is required):

PHASE: <milestone-name>
DETAIL: <optional context>
TESTS: <passed>/<total> passed, <failed> failed

The file already exists and reads `PHASE: SPAWNED` — the orchestrator wrote that
before spawning you. Overwrite it with the Write tool as usual; there is nothing
in it to preserve. Your first milestone write is also what tells the orchestrator
you are alive, so do not skip `READING_CODEBASE`.

Milestones to report (update the file BEFORE starting each phase):
- READING_CODEBASE — when you start exploring files. DETAIL: which directories/files
- WRITING_TESTS — when you start writing test code. DETAIL: number of test classes/cases
- RUNNING_TESTS_RED — after running tests that should fail. TESTS: 0/8 passed, 8 failed
- IMPLEMENTING — when writing production code. DETAIL: which files you're modifying
- RUNNING_TESTS_GREEN — after running tests that should pass. TESTS: 8/8 passed, 0 failed
- COMMITTING — when staging and committing. DETAIL: number of files staged
- CREATING_PR — when pushing and creating PR
- MERGING_PR — after merging the PR. DETAIL: PR number

This is critical for the orchestrator to track and report your progress to the user.

## Execute — do not describe or delegate

You are the agent that does this work. There is no other agent for you to hand off to, wait for, or monitor. If any part of this prompt mentions other issues running in the background, other sub-agents, or the orchestrator's monitoring loop, that is context about the SURROUNDING system, not an instruction for you to adopt the same posture. Read the codebase, write the code, run the tests, commit, push, open the PR — actually perform every step below. Do not respond with a description of what you would do, a status update about "the agent" (there is no other agent — you ARE the agent), or a message implying you are waiting for something else to finish. A response that does not contain actual tool calls performing this issue's work is a failure to follow this prompt.

## Response Format

Respond with EXACTLY one of these formats ONLY once you have actually completed (or genuinely exhausted attempts at) the implementation work above — not as a status update, not as an intermediate report, and never in place of doing the work:

SUCCESS:
PR_NUMBER: <number>
SUMMARY: <one-line description of what was implemented>
FILES_CHANGED: <count of files added or modified>
TESTS_WRITTEN: <count of test functions written>
TESTS_PASSED: <passed>/<total>

FAILED:
ERROR: <description of what went wrong>
ATTEMPTS: <what was tried>
LAST_ERROR_OUTPUT: <relevant error output>
```

---

##### Step 3B: Prompt for `audit` issues

Audit issues do NOT produce code or PRs. They scan the codebase and post a report as a comment on the issue.

```
Perform a security audit for GitHub issue #<N> (part of epic #$ARGUMENTS).

## Issue
Title: <title>
Body: <full issue body>

## Project Context
<project_summary — max 5 lines: tech stack, test command, validation command>

## Worktree — read before running anything

The code to audit lives in `<worktree>`. That is NOT necessarily the directory
you start in, and your working directory resets between every Bash call. Use
absolute paths under `<worktree>` for Glob/Grep/Read, and pass `<worktree>` to
any audit script that takes a target directory. An audit of the wrong tree
reports on code that is not under review — silently, since both trees are valid
checkouts.

Project policies are in these files — read them BEFORE starting your audit:
- <context_prefix>-root.md (project overview, naming conventions)
- <context_prefix>-backend.md (backend architecture, security patterns)
Read only the files relevant to your audit domain. Do NOT skip this step.

## Audit Instructions

You are performing a security AUDIT — your output is a structured report, NOT code changes.

1. Read the issue body carefully to understand which security domain to review.
2. Determine which domain this issue covers. Use the mapping below:

   - "dependency" / "dependencies" / "npm audit" / "pip-audit" → Run: `~/.claude/bin/deps-audit.sh`
   - "authentication" / "authorization" / "JWT" / "auth" → Review auth code: Glob for `**/auth/**`, read security.py, dependencies.py, permissions.py
   - "input validation" / "OWASP" / "XSS" / "SQL injection" → Search for injection patterns: raw SQL, dangerouslySetInnerHTML, subprocess, eval, user-controlled URLs
   - "file upload" / "photo" / "image" → Review upload handlers: Glob for `**/upload*`, `**/photo*`, check MIME validation, size limits, processing
   - "security headers" / "HTTP headers" / "CSP" / "HSTS" → Run: `~/.claude/bin/security-headers-check.sh <target-url-if-known>` and review middleware config
   - "rate limit" / "throttle" / "brute force" → Search for rate limiting: Grep for `rate_limit`, `throttle`, `slowapi`, `RateLimiter`. Map which endpoints are protected
   - "database" / "SQL" / "mass assignment" → Review ORM usage, check for raw SQL, verify sensitive fields excluded from responses
   - "infrastructure" / "secrets" / "Docker" / "session" / "cookie" → Run: `~/.claude/bin/secret-scan.sh` + `~/.claude/bin/env-audit.sh` + `~/.claude/bin/docker-audit.sh`
   - "pentest" / "ZAP" / "penetration" → Run: `~/.claude/bin/owasp-zap-scan.sh <target-url>` (only if a target URL is available, otherwise note it requires a running target)

3. Perform the domain-specific audit:
   - Run applicable `~/.claude/bin/` scripts
   - Use Glob, Grep, Read to systematically review relevant code
   - For each finding, record: severity (CRITICAL/HIGH/MEDIUM/LOW/INFO), file:line, description, remediation

4. Generate the audit report in this format:

```markdown
## Security Audit Report: <domain>

**Issue:** #<N>
**Date:** <today>
**Auditor:** Claude Code (automated)

### Executive Summary
<1-3 sentences: overall assessment>

### Findings

| # | Severity | Finding | File | Remediation |
|---|----------|---------|------|-------------|
| 1 | HIGH | ... | path:line | ... |

### Detailed Findings
<per finding: description, evidence, fix>

### Verified Controls
<what was checked and found secure — audit trail>

### Recommendation
<PASS / PASS WITH WARNINGS / FAIL>
```

5. Post the report as an issue comment:
   - Write report to `/tmp/<project>-security-audit-report-<N>.md` using the Write tool
   - Post: `gh issue comment <N> --body-file /tmp/<project>-security-audit-report-<N>.md`

## Tool Rules
- Use Glob/Grep/Read instead of Bash equivalents (find, grep, cat, head, tail)
- Use Write/Edit for file creation and modification — not Bash (echo, cat, sed, awk)
- Bash is for: git, gh, `~/.claude/bin/` scripts only

## Progress Reporting

Write your current phase to `/tmp/<project>-epic-progress-<N>.txt` using the Write tool at each milestone.
Format (one line per field, only PHASE is required):

PHASE: <milestone-name>
DETAIL: <optional context>

The file already exists and reads `PHASE: SPAWNED` — the orchestrator wrote that
before spawning you. Overwrite it with the Write tool as usual; there is nothing
in it to preserve. Your first milestone write is also what tells the orchestrator
you are alive, so do not skip `SCANNING_CODEBASE`.

Milestones to report (update the file BEFORE starting each phase):
- SCANNING_CODEBASE — when you start reviewing code. DETAIL: which directories
- RUNNING_AUDIT_SCRIPTS — when running audit scripts. DETAIL: which script
- ANALYZING_RESULTS — when processing results. DETAIL: findings count so far
- WRITING_REPORT — when writing the report. DETAIL: total findings and critical count
- POSTING_REPORT — when posting the comment

This is critical for the orchestrator to track and report your progress to the user.

## Execute — do not describe or delegate

You are the agent that performs this audit. There is no other agent for you to hand off to, wait for, or monitor. If any part of this prompt mentions other issues running in the background or the orchestrator's monitoring loop, that is context about the SURROUNDING system, not an instruction for you to adopt the same posture. Actually scan the codebase, run the audit scripts, write the report, and post the comment — perform every step below. A response that does not contain actual tool calls performing this audit is a failure to follow this prompt.

## Response Format

Respond with EXACTLY one of these formats ONLY once you have actually completed (or genuinely exhausted attempts at) the audit above — not as a status update and never in place of doing the work:

AUDIT_COMPLETE:
FINDINGS: <number of findings>
CRITICAL: <number of critical findings>
RECOMMENDATION: <PASS / PASS WITH WARNINGS / FAIL>
SUMMARY: <one-line summary>

FAILED:
ERROR: <description of what went wrong>
ATTEMPTS: <what was tried>
LAST_ERROR_OUTPUT: <relevant error output>
```

### Reset the progress file before every spawn

Progress file names are fixed per epic and per issue, so they are reused. The
same path is written by every run: the first attempt at a sub-issue and its
re-spawn after a recovery, the first Phase Final and the Phase Final that runs
again after a late sub-issue is merged.

Nothing clears them. A second run therefore starts by reading the previous run's
file, which already shows that run's last milestone (`MERGING_PR`,
`POSTING_REPORT`, or `DONE` for a verification agent) — so monitoring ends
immediately, and the previous run's `DETAIL` is reported as the new agent's
result. That is not a
delayed or partial answer; it is a complete, plausible, wrong one, and nothing in
the file says which run wrote it. The observed case relayed a WARN that an
earlier round had already found and fixed, and the new agent then overwrote the
evidence.

**So: immediately before every `Task` spawn that has a progress file, overwrite
that file with the Write tool.** Use the spawn's own path and nothing else:

```
PHASE: SPAWNED
SPAWNED_AT: <YYYY-MM-DD HH:MM:SS>
DETAIL: <what was spawned> not started yet
```

This applies to all of them, with no exceptions:

| Spawn | File |
|---|---|
| Per sub-issue (Step 1b above) | `/tmp/<project>-epic-progress-<N>.txt` |
| Re-spawn after a recovery | `/tmp/<project>-epic-progress-<N>.txt` |
| Phase Final — Validation & Tests | `/tmp/<project>-epic-verify-validation-<epic>.txt` |
| Phase Final — Runtime & Smoke Test | `/tmp/<project>-epic-verify-runtime-<epic>.txt` |

Write it, capture the spawn epoch (below), then spawn, then start monitoring — in
that order. Resetting after the spawn races the agent's own first write and can
erase it.

A re-spawn is the case most easily missed, because by then the file is the one
you have been reading all along and looks like live state. It is the dead
agent's last words.

**Every `wait-for-pattern.sh` call on a progress file also passes the spawn
time** — the reset and the flag guard the same mistake from two directions, and
the flag is the half that still holds if a reset is ever skipped.

Capture the epoch with its own Bash call, right after the reset and before the
spawn:

```bash
date +%s
```

Note the printed number and pass it **as a literal** to every wait for this
spawn. Never `SPAWNED_AT=$(date +%s)`: shell state does not survive between Bash
calls, so from the second wait on the variable is empty and the guard is gone.

```bash
~/.claude/bin/wait-for-pattern.sh --newer-than 1791990000 \
    /tmp/<project>-epic-progress-<N>.txt \
    'PHASE: (READING_CODEBASE|WRITING_TESTS|RUNNING_TESTS_RED|IMPLEMENTING|RUNNING_TESTS_GREEN|COMMITTING|CREATING_PR|MERGING_PR)' 580 20
```

That is the first wait after a spawn: any milestone means the agent is alive.
Step 3C below says how the pattern narrows from there (the list shown is the
`implement` one; an `audit` agent's runs from `SCANNING_CODEBASE` to
`POSTING_REPORT`). Never wait for `DONE` or
`FAILED` in a sub-agent's progress file: no sub-agent writes either, so such a
wait can only time out.

#### Step 3C: Monitor sub-agent progress

**⚠️ TOOL RULE: Wait on progress files with `~/.claude/bin/wait-for-pattern.sh` and read them with the Read tool. NEVER use Bash commands like `tail`, `cat`, `grep`, `head` or `sleep` loops for monitoring — these will be blocked by permissions and stall the epic.**

Two signals tell you what a background sub-agent is doing, and nothing has to be
polled for either:

- **The hand-back** — the agent's final report (SUCCESS / AUDIT_COMPLETE /
  FAILED), followed by a task-completion notification. This is the only
  authority on whether the agent finished, and what it reports.
- **The progress file** — the only live signal between milestones. It says how
  far the agent got, never that it is done.

After spawning the background sub-agent, loop:

1. **Wait for the next milestone(s)**, never the current one — a pattern that
   matches the phase already in the file returns at once and loops without
   waiting. List *every* later milestone, since an agent may skip one:
   ```bash
   # file currently shows IMPLEMENTING:
   ~/.claude/bin/wait-for-pattern.sh --newer-than <spawn-epoch> \
       /tmp/<project>-epic-progress-<N>.txt \
       'PHASE: (RUNNING_TESTS_GREEN|COMMITTING|CREATING_PR|MERGING_PR)' 580 20
   ```
   with `timeout: 600000` on the Bash call. `<spawn-epoch>` is the literal number
   captured before the spawn (see "Reset the progress file before every spawn")
   — the same number for every wait of this spawn. Milestone order is the list in
   the sub-agent's prompt: Step 3A for `implement`, Step 3B for `audit`.
2. **Keep the script timeout at least ~20 s below the Bash tool timeout** (580 s
   against 600 000 ms). The script needs time to print and exit; at 590 s the
   harness has moved the call to the background instead of returning it.
3. **On a match (exit 0):** Read the file for the `PHASE:`, `DETAIL:` and
   `TESTS:` fields and report to the user:
   ```
   ⏳ #<N> (<title>): <human-readable phase>
   ```
   - If TESTS line is present, append: `— X/Y passed, Z failed`
   - If DETAIL line is present, append in parentheses: `(modifying auth_service.py)`

   Then wait again, with the pattern narrowed to the milestones after this one.
4. **On a timeout (exit 1):** not a failure. The script prints the file's
   current contents; that is the status update to relay ("still at
   IMPLEMENTING"). Then wait again with the same pattern.
5. **Once the file shows the last milestone** (`MERGING_PR` for implement,
   `POSTING_REPORT` for audit): stop waiting on the file and end the turn. The
   hand-back arrives as the next message; proceed to Step 4 with it.
6. **If the hand-back arrives first** — an agent that stops with FAILED before
   its last milestone — it is the result. Because a foreground wait cannot be
   interrupted, a hand-back can sit for up to one wait timeout before you see it;
   that is the accepted cost of a blocking wait.
7. **If there is no hand-back and no progress-file change for an extended
   period**, the agent may have died silently: follow "Sub-agent Liveness &
   Recovery" below before re-spawning anything.

**A last milestone right after the spawn is a result you have not earned.** An
agent that genuinely got there passed through `READING_CODEBASE`, `IMPLEMENTING`
and the rest first; a `MERGING_PR` that is there within seconds of the spawn
almost always belongs to the previous run (see "Reset the progress file before
every spawn"). The reset and `--newer-than` together prevent this, so a fast last
milestone is also the signal that both were skipped. Before reporting it:

- Check the file still carries the `SPAWNED_AT` line the reset wrote, and that
  the phases above it are ones *this* run could have reached. A last milestone
  with no `SPAWNED_AT` above it was never reset.
- Check the `DETAIL` against work this run has actually done. A detail naming a
  file, a finding or a fix you already saw resolved in an earlier round is the
  earlier round talking.
- Wait for the hand-back. A real completion sends one; a stale file does not.
  The hand-back, not the file, is the authority on whether the agent finished.

Report it as a result only once all three agree. If they do not, reset the file
and treat the agent as still starting.

**Two further false-alarm sources to avoid when judging liveness:**

- **Never use repo file mtimes as a liveness signal** (e.g. `find backend/ frontend/ -newermt '...'`). Under the sandbox this returns nothing while the agent is demonstrably editing files — it will report a healthy agent as dead. The progress file is the signal; the hand-back (or its absence, per "Sub-agent Liveness & Recovery") is the proof.
- **A silent progress file is not by itself proof of death.** An agent making a large edit or thinking through one spot can go a long time without hitting a milestone — the progress file only advances at milestones, not continuously. Treat silence under ~40 minutes as "still working", and run the clock from when you *started watching*, not from the mtime left behind by a previous (dead) agent — otherwise the timer fires the instant you restart.

### Sub-agent Liveness & Recovery

A sub-agent can die mid-task without ever sending a hand-back or writing a final progress line. This is distinct from a `FAILED` response (which is an active, intentional report) and distinct from "still working, hasn't hit a milestone yet" (a fresh agent may take several minutes before its first progress-file write). Do not assume either of the other two cases — verify.

**Also watch for a second, different failure signature:** a sub-agent that terminates after only 1-2 tool calls with a vague, self-referential, non-implementing response (e.g. "the agent is running in the background, I'll wait for it to complete") instead of actually doing the work or returning SUCCESS/FAILED. This is not a silent death — it sent a normal completion notification — but it is equally a non-result: no branch, no commits, no PR. Detect it the same way as a silent death (the `git -C <worktree> log`/`status` checks in step 2 below) since the response text alone is not trustworthy signal that real work happened.

**When either signature is suspected, before concluding anything is lost:**

1. Establish whether the agent is confirmed dead, not just slow. It is when either holds:
   - a task-completion notification arrived without a usable hand-back (no
     SUCCESS / AUDIT_COMPLETE / FAILED block), or
   - no notification and no progress-file change for ~40 minutes, with the clock
     started when you began watching this spawn.

   Where the harness provides `TaskOutput`, it is an optional stronger check:
   `block: false` on the task ID erroring with "No task found" confirms the
   process is gone without waiting out the 40 minutes.
2. Check the expected sub-branch for real work, in this order. **Every command
   here needs `-C <worktree>`** — this section stashes and deletes, so aiming it
   at the wrong tree destroys work instead of rescuing it:
   - `git -C <worktree> log <expected-sub-branch> --oneline -5` — did it commit? Compare against the feature branch tip to see if there are new commits.
   - `git -C <worktree> branch -a | grep <N>` — does a remote-tracking branch exist (was anything pushed)?
   - `~/.claude/bin/gh-save.sh` + `gh pr list --search "<N> in:title"` — was a PR already opened?
   - `git -C <worktree> status --short` on the **currently checked-out branch** — same-wave sub-agents share one working tree (see above), so a dead agent's uncommitted work may be sitting on whatever branch happens to be checked out right now, not necessarily its own sub-branch.
3. **Never discard uncommitted work found this way.** If real, relevant changes are sitting uncommitted:
   - `git -C <worktree> stash push -u -m "orphaned #<N> work from dead sub-agent: <short description>"` — never `git checkout --` or `git clean` a dead agent's edits.
   - Note the stash reference so it can be referenced when re-spawning. A stash belongs to the repository, not the tree, so say which worktree it was taken from.
4. If a sub-branch has zero commits (identical tip to the feature branch) and nothing was stashed for it, it is safe to delete (`git -C <worktree> branch -d <sub-branch>`) before re-spawning — nothing is lost.
5. **Re-spawn** with an explicit note in the prompt. **First reset
   `/tmp/<project>-epic-progress-<N>.txt`** (see "Reset the progress file before
   every spawn") — the dead agent's file is still there, and on a re-spawn it is
   the file you have been reading all along, so it reads like live state rather
   than a leftover:
   - State plainly that a previous attempt died and this is a fresh attempt.
   - If a stash exists, point to it by name/message and say it MAY be inspected for reference (`git -C <worktree> stash show -p stash@{N}`) but must not be blindly applied — treat it as unverified, not a starting point to resume from.
   - If the second failure signature (confused non-response) was the trigger, add an explicit instruction to actually perform the implementation and not just describe or delegate it (see the hardened Response Format instruction below).
6. After a sub-agent DOES complete successfully following a recovery, verify no stale duplicate files are left on the shared working tree from the dead attempt (`git -C <worktree> status --short`) — diff any untracked leftovers against the new committed version; if byte-identical, they are safe to `git clean` away; if they differ, investigate before removing.

#### Step 3C (continued): Phase display mapping and result line

**Phase display mapping** (use these human-readable labels in the status
updates of Step 3C):

   | Progress file value | Display to user |
   |---|---|
   | SPAWNED | Starting up |
   | READING_CODEBASE | Analyzing codebase |
   | WRITING_TESTS | Writing tests |
   | RUNNING_TESTS_RED | Running tests (RED phase) |
   | IMPLEMENTING | Writing implementation |
   | RUNNING_TESTS_GREEN | Running tests |
   | REFACTORING | Refactoring |
   | COMMITTING | Committing changes |
   | CREATING_PR | Creating pull request |
   | MERGING_PR | Merging PR |
   | SCANNING_CODEBASE | Scanning codebase |
   | RUNNING_AUDIT_SCRIPTS | Running audit scripts |
   | ANALYZING_RESULTS | Analyzing results |
   | WRITING_REPORT | Writing report |
   | POSTING_REPORT | Posting report |
   | DONE | Complete |

**On the hand-back**, report the final result to the user before proceeding
   — for an implement issue only after the merge check in Step 4:
   - For implement: `✅ #<N> — <summary> | PR #<pr> | <files> files | <tests_passed>/<tests_total> tests`
   - For audit: `🔍 #<N> — <summary> | <findings> findings, <critical> critical | <recommendation>`
   - For failure: `❌ #<N> — Failed: <error summary>`

#### Step 4: Handle sub-agent result

Parse the sub-agent's response:

**On audit complete** (response contains `AUDIT_COMPLETE`):
- Extract findings count, critical count, recommendation, and summary
- Record: issue #N → 🔍 Audited (<recommendation>)
- If recommendation is PASS: mark as ✅ in tracking PR
- If recommendation is PASS WITH WARNINGS: mark as ⚠️ in tracking PR
- If recommendation is FAIL: mark as ❌ in tracking PR, create follow-up issue for critical findings
- No PR is created for audit issues — the report is posted as an issue comment by the sub-agent

**On success** (response contains `SUCCESS`):
- Extract PR number, summary, files changed, tests written, and tests passed
- **Verify the merge before reporting anything.** Neither the progress file nor
  the hand-back is proof that the PR landed: `MERGING_PR` may be written before
  the merge completes, and the CI gate can leave the PR open after it. Check it:
  ```bash
  ~/.claude/bin/gh-save.sh /tmp/<project>-sub-pr-<N>.json pr view <PR_NUMBER> --json state,mergedAt
  ```
  Read the file. Only `"state": "MERGED"` with a `mergedAt` timestamp counts as
  complete. An open PR is not a success: report it with its PR number and
  handle it as a failure (below), so its dependents are skipped.
- Record: issue #N → ✅ Complete, PR #X

**On failure** (response contains `FAILED`):
1. **Create bug issue** — write body to `/tmp/<project>-bug-epic-<N>.md`:

```markdown
## Context
- Epic: #$ARGUMENTS
- Sub-issue: #<N> — <title>
- Worktree: <worktree>
- Feature branch: <feature_branch>

## Error
<error from sub-agent response>

## What Was Attempted
<attempts from sub-agent response>

## Last Error Output
<last_error_output from sub-agent response>

## Suggested Next Steps
- Investigate the error manually
- Check if dependencies are correctly set up
```

```bash
gh issue create --title "🐛 [Epic #$ARGUMENTS] Bug: <description>" --label bug --body-file /tmp/<project>-bug-epic-<N>.md
```

2. **Clean up failed branch** (if it was pushed) — only after step 3 of
   "Sub-agent Liveness & Recovery" has confirmed nothing uncommitted is left on
   it. `-D` discards unmerged commits:

```bash
git -C <worktree> checkout <feature_branch>
git -C <worktree> branch -D issue-<N>-<description>
```

3. **Mark dependent issues as skipped** — any issue in later waves that depends on this failed issue cannot proceed. Track which issues are skipped and why.

#### Step 5: Update tracking PR

After each sub-issue (success or failure), update the tracking PR:
- Update status in the tracking table (✅ Complete, ❌ Failed, ⏭️ Skipped)
- Update progress percentage
- Add PR link for successful issues
- Add bug issue link for failures

Write updated body to `/tmp/<project>-tracking-pr-update-$ARGUMENTS.md`, then:
```bash
gh pr edit <tracking_pr> --body-file /tmp/<project>-tracking-pr-update-$ARGUMENTS.md
```

## Phase Final: Verification & Wrap-up

**CRITICAL: NEVER merge PRs into `develop` or `main`. NEVER close the parent issue. NEVER push to `main` or `develop` directly. The tracking PR stays as a draft for the user to review and merge manually.**

**CRITICAL: Phase Final runs ALL verification steps as sub-agents.** The orchestrator's context is depleted after monitoring waves of sub-issues. Each verification step gets a fresh context window to do its job properly. The orchestrator only collects results and builds the summary.

**Verification model: `sonnet`.** This is the one place the model of the
Phase Final checks is set; below it is written `<verify_model>`, and the Step 1
and Step 2 spawns pass `subagent_type: "general-purpose"` with
`model: "<verify_model>"`, which means `model: "sonnet"` in the call (a fork
would ignore the model, so never spawn these as a fork).
They also fix what they find: Step 1 commits fixes for failed validation and
regressions and deletes tests on collection errors, Step 2 fixes failed
migrations. The check on that work is the human review of the epic PR, and #272
accepted that trade-off (D4, D5 and D14). Step 3 (auth) and Step 4 (E2E) pass
no `model`: they write tests and fixes in a security-sensitive area or a
permanent artefact, which stays on the session model (D6, D7), as does the
sub-issue implementer of Step 3 in Phase 1-N (D3).

**If this is not the epic's first Phase Final** — a late sub-issue was merged
after the first round, so verification runs again — then both verification
progress files already hold a completed run. Reset each one before its spawn
(Steps 1 and 2 below say where). If you read them for status, a `DONE` there
within seconds is the first round answering, and its warnings are findings you
have already dispositioned: the result is the agent's hand-back (Step 5), never
the file.

**Every prompt below opens with this block**, with `<worktree>` filled in. A
fresh context window inherits none of the Worktree section above, and these
agents commit to a shared branch:

```
## Worktree — read before running anything

Everything you verify lives in `<worktree>`. That is NOT necessarily the
directory you start in, and your working directory resets between every Bash
call, so `cd` cannot fix it once and exported variables do not survive. Use
`git -C <worktree> ...`, `~/.claude/bin/git-commit.sh --repo <worktree> ...`,
absolute paths under `<worktree>` for Read/Edit/Write/Glob/Grep, and
`<worktree>/bin/<script>` for project scripts. Verifying the wrong tree reports
green for code that is not under review, and committing to it lands your changes
on another session's branch — both silently, since both trees are valid checkouts.
```

### Step 1: Spawn verification sub-agent — Validation & Tests

**First reset `/tmp/<project>-epic-verify-validation-<epic>.txt`** with the Write
tool (see "Reset the progress file before every spawn"). Phase Final is the step
most likely to run twice on one epic — a late sub-issue merged after the first
round sends it through again, against a file that already says `DONE`.

Then spawn a background agent with `subagent_type: "general-purpose"` and `model: "<verify_model>"` (Phase Final, above):

```
## Task: Project Validation & Test Suite for Epic #<epic_number>

You are verifying the feature branch `<feature_branch>` after all sub-issues have been merged.

Project policies are in these files — read them BEFORE starting:
- <context_prefix>-root.md (project overview, dev commands)
- <context_prefix>-backend.md (backend architecture — if backend changes)
- <context_prefix>-frontend.md (frontend architecture — if frontend changes)

### Step 1: Run project validation

```bash
git -C <worktree> checkout <feature_branch>
```

Then run the project's validation chain (e.g. `npm run validate:all`) from
`<worktree>` — many such chains resolve paths relative to the current directory,
so running it elsewhere validates the wrong tree.

If validation fails, fix issues and commit directly to the feature branch with
`~/.claude/bin/git-commit.sh --repo <worktree> "..."`.

**Before committing anything here, check WHAT the validation changed.** Chains
like `validate:all` typically end in a formatter and a code generator, and both
WRITE to the tree. That churn is unrelated to the epic (regenerated API specs
often differ only in unicode escaping), and this step is the one place the
instruction above says to commit directly to a shared branch — so it is exactly
where churn gets committed under a plausible-looking message.

```bash
git -C <worktree> status --short   # anything you did not touch on purpose?
git -C <worktree> diff --stat      # churn is usually a large diff in a generated file
```

Revert generated-file churn (`git -C <worktree> checkout -- <file>`) and commit only real
fixes. If the diff is genuine (you changed a backend schema), regenerate
deliberately and say so in the commit message.

Scope the effort to what the epic actually touched: a check that cannot fail
because of this epic's diff is wall-clock, not evidence. If the whole epic was
frontend-only, the backend validators and the throwaway backend venv rebuild
prove nothing — prefer the project's scoped variant where one exists.

### Step 2: Scoped regression tests

Do NOT run the full test suite — sub-agents already ran their relevant tests.
Instead, run only test files related to files changed by the epic:

1. Get changed source files (not tests):
```bash
git -C <worktree> diff develop..<feature_branch> --name-only -- '*.py' '*.ts' '*.tsx' | grep -v test
```

2. For each changed source file, find related test files using Glob/Grep:
   - `backend/app/services/foo_service.py` → `backend/tests/**/test_foo*`
   - `backend/app/api/foo.py` → `backend/tests/**/test_foo*`
   - `frontend/src/pages/FooPage.tsx` → `frontend/src/**/__tests__/Foo*`

3. Run ONLY those test files with a generous timeout (tests may take minutes per file),
   through the project's documented test entry point and its path convention
   (project CLAUDE.md, test docs). Only when the project names none, fall back
   to `project-test.sh` with absolute paths under `<worktree>`:
```bash
~/.claude/bin/project-test.sh <worktree>/<test-file-1> <worktree>/<test-file-2> ... -v
```
Use `timeout: 600000` (10 minutes) on the Bash call.

4. **CRITICAL — test run management:**
   - NEVER start a new test run if a previous one is still running or timed out. If Bash times out, the tests are still running in the background — do NOT launch another run (this causes parallel test suites competing for DB connections).
   - If the Bash call times out: report WARN with "tests still running after timeout, likely too many test files scoped" and stop. Do NOT retry.
   - If tests fail: check if failures are pre-existing (run same test on develop). Only fix regressions introduced by this epic.

5. Verify the whole test tree still **loads**, which is cheap (seconds) and
   independent of how many test files step 2 scoped. Pass `--collect-only -q`
   to the project's documented test entry point; only when it names none:
```bash
~/.claude/bin/project-test.sh --collect-only -q
```
Use the project's equivalent in other ecosystems (`npx tsc --noEmit`,
`go vet ./...`); the question is "can the test tree still be loaded", not pytest.

This is the one check an epic needs more than a single issue does. Sub-issue A
removes a symbol that a test added by sub-issue B imports, and neither agent
sees it: each scoped its tests to its own diff, and the breakage only exists
once both are merged into `<feature_branch>`. The per-issue runs were honestly
green; the merged tree is not. A collection error aborts the entire suite, so
leaving it in place means no test in the project runs at all.

Treat a collection error as FAIL, never as a warning to pass along: fix the
import or delete the test whose behaviour the epic removed, then commit to the
feature branch as above.

### Step 3: Report

Write progress to `/tmp/<project>-epic-verify-validation-$ARGUMENTS.txt` with the
Write tool. It already reads `PHASE: SPAWNED` — the orchestrator wrote that
before spawning you; overwrite it, there is nothing in it to preserve.

PHASE: RUNNING_VALIDATION / RUNNING_TESTS / FIXING / DONE
DETAIL: <what's happening>

## Response Format

VALIDATION_COMPLETE:
VALIDATE_ALL: PASS/FAIL — <details>
TEST_SUITE: PASS/FAIL — <passed>/<total> tests (scoped to changed files)
COLLECTION: PASS/FAIL — <collected count, errors> (e.g., 6032 collected, 0 errors)
FIXES_COMMITTED: <number of fix commits, 0 if none>

FAILED:
ERROR: <description>
```

### Step 2: Spawn verification sub-agent — Runtime & Smoke Test

**First reset `/tmp/<project>-epic-verify-runtime-<epic>.txt`** with the Write
tool (see "Reset the progress file before every spawn").

Then spawn a background agent with `subagent_type: "general-purpose"` and `model: "<verify_model>"` (Phase Final, above):

```
## Task: Runtime Verification & Smoke Test for Epic #<epic_number>

You are verifying that the application works at runtime after all sub-issues for epic #<epic_number> have been merged into `<feature_branch>`.

Project policies are in these files — read them BEFORE starting:
- <context_prefix>-root.md (project overview, dev commands)

### Step 0: Find the project's own commands

This step is project-specific — never guess a container name or a script path.
Read `<worktree>/CLAUDE.md` and the compose file to establish, before running
anything:

- `api_container` — the service/container running the API (`docker compose ps`,
  or the service key in `docker-compose.yml`)
- `restart_cmd` — how this project restarts its stack. Many projects wrap this
  in `stop.sh`/`start.sh` scripts, because a plain `docker compose restart`
  leaves services behind a `depends_on` health gate untouched. Prefer the
  project's own scripts where they exist
- `login_script` — the project's API login helper, if it has one

If a project defines none of these, skip the steps below that depend on it and
report SKIP with the reason. A step that cannot be run is not a failure.

**Also establish which tree the containers actually serve.** Compose files
commonly bind-mount the MAIN worktree, so a stack started from a linked one runs
the wrong source and a restart can write files back into a tree nobody is working
in. Check the mount paths in the compose file against `<worktree>`. If they point
elsewhere, say so in your report rather than reporting a green runtime for code
that is not under review — the containers are evidence about whichever tree they
mount, not about this one.

### Step 1: Rebuild containers if dependencies changed

Check if dependency files were modified:

```bash
git -C <worktree> diff develop..<feature_branch> --name-only | grep -E "(package\.json|package-lock\.json|requirements\.txt|pyproject\.toml|uv\.lock)"
```

If any dependency file changed, run `<restart_cmd>` — a dependency change needs
a rebuild, not a plain restart. Then wait for health:
`~/.claude/bin/wait-for-healthy.sh <api_container>`

### Step 2: Container health check

```bash
~/.claude/bin/docker-health-check.sh [project-dir] [--filter PREFIX] [--timeout SECS]
```

If containers are down or unhealthy:
1. Run `<restart_cmd>`
2. Wait 15 seconds, re-check
3. After 1 failed retry: report failure but continue

### Step 3: API smoke test

```bash
~/.claude/bin/smoke-test.sh [base-url] [--health-token TOKEN]
```

### Step 4: Migration check (if a migration tool is detected)

- Run the project's "current revision" command in the API container (for
  alembic: `docker exec <api_container> alembic current`) and verify no errors
- Check `docker logs <api_container> --tail 20` for migration failures
- If migrations failed: investigate and fix

### Step 5: Login smoke test

If the project has a login script, use it to verify a test account can log in:
```bash
<login_script> admin
```
If it fails with 502/500: the API is broken — investigate container logs.
If the project has no such script, report SKIP.

### Step 6: Report

Write progress to `/tmp/<project>-epic-verify-runtime-$ARGUMENTS.txt` with the
Write tool. It already reads `PHASE: SPAWNED` — the orchestrator wrote that
before spawning you; overwrite it, there is nothing in it to preserve.

PHASE: REBUILDING / HEALTH_CHECK / SMOKE_TEST / MIGRATION_CHECK / LOGIN_TEST / DONE
DETAIL: <what's happening>

## Response Format

RUNTIME_COMPLETE:
DEP_REBUILD: PASS/SKIP — <details>
CONTAINERS: PASS/WARN/FAIL — <X/Y healthy>
API_HEALTH: PASS/WARN/FAIL — <details>
MIGRATIONS: PASS/WARN/FAIL — <current vs head>
LOGIN_TEST: PASS/FAIL — <details>

FAILED:
ERROR: <description>
```

### Step 3: Spawn verification sub-agent — Cross-cutting auth (conditional)

**Only spawn if any sub-issue was marked `auth_impact: true` in Phase 1-N.**

```
## Task: Cross-cutting Auth Verification for Epic #<epic_number>

You are checking that new user statuses or roles introduced by epic #<epic_number> are properly handled by existing auth guards.

### Step 1: Find new statuses/roles

Search the feature branch diff for new statuses/roles:
```bash
git -C <worktree> diff develop..<feature_branch>
```
Look for: enum additions (Python `class ...Status`, `ALTER TYPE ADD VALUE`), new role constants, new permission levels.

### Step 2: Verify auth guards

For each new status/role found:
- Read the auth guard (e.g., `<worktree>/…/auth/dependencies.py`)
- Check if the guard explicitly handles the new status
- Write a targeted test that creates a user with the new status and verifies expected behavior

### Step 3: Run tests

Run only the test files you wrote, through the project's documented test entry
point and its path convention (project CLAUDE.md, test docs). Only when the
project names none, fall back to absolute paths under `<worktree>`:
```bash
~/.claude/bin/project-test.sh <worktree>/<test-file> -v
```

If tests fail: fix on the feature branch and commit with
`~/.claude/bin/git-commit.sh --repo <worktree> "..."`.
If no new statuses/roles found: report SKIP.

## Response Format

AUTH_CHECK_COMPLETE:
NEW_STATUSES: <list or "none found">
RESULT: PASS/FAIL/SKIP — <details>
```

### Step 4: Spawn verification sub-agent — E2E Smoke Test (conditional)

**Skip if the epic is a pure backend/infrastructure change with no user-facing effect.**

```
## Task: E2E Smoke Test for Epic #<epic_number>

You are writing and running a minimal Playwright smoke test to verify that the UI changes from epic #<epic_number> work at runtime.

Project policies are in these files — read them BEFORE starting:
- <context_prefix>-root.md (project overview)
- <context_prefix>-frontend.md (frontend architecture, testing patterns)

### Step 1: Determine the epic's UI domain

Based on the epic scope, classify what area was touched:

| Epic domain | Auth needed? | What to test |
|---|---|---|
| Public pages (landing, pricing, legal) | No | Pages load, content renders |
| Auth flow (login, register, password) | No | Forms render, validation works |
| Profile/search/matching | Yes (test account) | Key pages load, data displays |
| Admin panel | Yes (admin account) | Admin pages load, tables render |

### Step 2: Write a targeted smoke test

Create `<worktree>/tests/e2e/<epic-domain>-smoke.spec.ts`

Read the actual frontend components you are writing selectors for — never guess headings, aria-labels, or DOM structure.

Keep it minimal:
- Each touched page/route loads without errors
- Key content visible (headings, data)
- No JavaScript console errors

### Step 3: Run the smoke test

Run it from `<worktree>` — Playwright resolves its config and test paths relative
to the current directory, so running it elsewhere tests the wrong tree:

```bash
npx playwright test tests/e2e/<epic-domain>-smoke.spec.ts --project=<project-name>
```

If tests fail: fix and retry once.

### Step 4: Commit the smoke test

The smoke test is a permanent artefact — commit it to the feature branch:
`~/.claude/bin/git-commit.sh --repo <worktree> "..."`.

## Response Format

E2E_COMPLETE:
DOMAIN: <epic domain>
TESTS: <passed>/<total>
COMMITTED: true/false

FAILED:
ERROR: <description>
```

### Step 5: Collect results and show summary

Wait for each verification agent's hand-back: end the turn after spawning them,
and each final report arrives as a message followed by its task-completion
notification. Parse each result from its hand-back, not from its progress file.
A verification agent that never hands back is handled as in "Sub-agent Liveness
& Recovery".

**Sync Closes statements:** Ensure all completed sub-issue numbers are in the tracking PR body as `Closes #<N>` statements. Failed and skipped issues should NOT have Closes statements.

Display a final report:

```markdown
## Epic #$ARGUMENTS — Implementation Complete

### Results
| # | Issue | Type | Status | PR/Report |
|---|-------|------|--------|-----------|
| 1 | #XX — Title | impl | ✅ Merged | PR #YY — 4 files, 12/12 tests |
| 2 | #XX — Title | audit | 🔍 PASS | 3 findings, 0 critical |
| 3 | #XX — Title | audit | ⚠️ WARNINGS | 5 findings, 1 critical |
| 4 | #XX — Title | impl | ❌ Failed → Bug #ZZ | - |
| 5 | #XX — Title | impl | ⏭️ Skipped (depends on #XX) | - |

### Verification
| Check | Status | Details |
|-------|--------|---------|
| Validation | PASS/FAIL | validate:all result |
| Test Suite | PASS/FAIL | X/Y passed |
| Test Collection | PASS/FAIL | N collected, M errors |
| Dep Rebuild | PASS/SKIP | containers rebuilt for new deps |
| Containers | PASS/WARN/FAIL/SKIP | X/Y healthy |
| API Health | PASS/WARN/FAIL/SKIP | endpoints summary |
| Migrations | PASS/WARN/FAIL/SKIP | current vs head |
| Login Test | PASS/FAIL/SKIP | admin login result |
| Auth Check | PASS/FAIL/SKIP | cross-cutting auth |
| E2E Smoke | PASS/WARN/FAIL/SKIP | X/Y passed |

### Statistics
- ✅ Implemented: X of Y
- 🔍 Audited: X (PASS: X, WARNINGS: X, FAIL: X)
- ❌ Failed: X (bug issues created: #AA, #BB)
- ⏭️ Skipped: X

### Tracking PR
<tracking-pr-url>

The tracking PR is ready for manual review and merge to develop.
```

