---
name: release-pr
description: Create the release PR from develop to the release branch (master, main, or whatever the repo uses): inspect what changed since the last tag, decide the semver bump, apply the release:major/minor/patch label when the repo's tag workflow reads one, and write the release body. Use for "release to master", "release to main", "promote develop", "make a release PR", "cut a release", "new version tag".
argument-hint: [major|minor|patch]
user-invocable: true
---

# Release PR: develop → the release branch

Promotes the accumulated `develop` batch to the release branch (`master` in the
examples below; `main` or another name in many repos). In a repo with the semver
machinery, merging the PR is what creates the version tag and triggers the
staging deploy, so the **label is load-bearing**: `semver-tag.yml` reads the
merged PR's `release:*` label and computes the new tag from it. A wrong label
ships a wrong version number; a missing label fails the merge.

**You do not create the tag.** Do not run `git tag`. The workflow does it, or,
in a repo without one, nobody does as part of this skill.

## Step 1: Collect the facts

```bash
bash ~/.claude/skills/release-pr/collect.sh --repo OWNER/NAME [--base <release-branch>] [--head develop]
```

Omit `--repo` to let it resolve via `gh repo view`. Omit `--base` to let it pick
the release branch: the repo's GitHub default branch, or, when that is `develop`
itself, the first existing `origin/master`, `origin/main`. Pass `--base` when the
release branch has another name. Read-only: it fetches and inspects, never writes
a ref.

**A non-zero exit stops the release.** It means a branch is missing, base and
head are the same, or a comparison failed; the message says which, and for a
missing ref it lists the remote branches. Fix the arguments and rerun; never write a body from a
partial report.

The `=== REPO ===` line, `OWNER/NAME  (develop -> <release-branch>)`, names the
release branch every later step uses. Output sections:

| Section | What it decides |
|---|---|
| RELEASE MACHINERY | whether the label, tag and AGENT-REVIEW steps apply (Step 1b) |
| REQUIRED CHECKS | which absent checks block the merge (Step 5) |
| CURRENT VERSION | the three candidate tags; you pick one |
| SIZE | the "N merged PRs, N commits, N files, +N/−N" opening line |
| BEHIND CHECK | **stop condition**, see below |
| MERGED PRs IN THIS BATCH | the list you write the body from |
| SEMVER SIGNALS | migrations, lockfiles, env vars, API surface |

**BEHIND CHECK is a gate.** Merge commits from past releases are expected.
A *non-merge* commit on the release branch only means a hotfix landed directly
there and is not in develop. Back-merge it into develop before releasing, or the
release silently ships around it.

## Step 1b: Check the release machinery

Read the RELEASE MACHINERY section:

| Line | Present | Absent (`none`) |
|---|---|---|
| `semver:` | `present`: follow every step as written | `absent`: no `--label`, no version in the title, and say in the body that the repo has no semver workflow, so this merge creates no tag. Skip the label gotchas. `unknown`: `gh` could not list labels; run `gh label list --search release:` yourself before deciding |
| `AGENT-REVIEW template:` | include the AGENT-REVIEW section | leave it out |
| `workflows on <branch>:` | name the deploy workflow the merge triggers in the Deploy note | say the merge triggers no deploy |

Never apply a `release:*` label nothing reads, and never create the labels or
workflows from this skill: that is a separate decision for the repo owner.

## Step 2: Decide the bump

Skip this step when Step 1b found `semver: absent`: no workflow turns a bump
into a tag, so there is nothing to decide.

Answer one question: **could a user do something after this release they could
not do before?**

| Bump | When | Real example |
|---|---|---|
| `major` | breaking change consumers must react to: removed/renamed route or response field, a migration dropping data still in use, a config rename with no fallback | a response field consumers still read is renamed with no fallback |
| `minor` | new capability that did not exist in the previous tag | a kill-switch that lets an operator disable registration at runtime |
| `patch` | fixes, refactors, docs, dependency bumps, tests. No new capability | backups produced archives that could not be restored; "fixes a path that was already supposed to work" |

Mixed batch → the highest bump present wins. A batch with one new feature and
twelve fixes is `minor`.

If the argument (`$ARGUMENTS`) names a bump, use it. Otherwise decide from the
signals and **state the reasoning in the PR body**, as every past release does.

## Step 3: Write the body

Write to `/tmp/<project>-pr-body-release-<version>.md` with the Write tool
(never a heredoc), then pass it as `--body-file`.

Structure, consistent across every release since v1.5.0:

```markdown
## Release develop → <release-branch> (vOLD → vNEW)

Promotes the current `develop` batch (N merged PRs, N commits, N files,
+N/−N) to `<release-branch>`, tagging a semver release and deploying to **staging**.

`release:<bump>`: <one paragraph justifying the bump, naming what is new or
what class of thing is fixed, and explicitly noting what is NOT affected:
"no breaking API change and no schema change".>

### <Thematic heading, not a PR number> (#issue, PR #n)

<What was broken or missing, why it mattered, how it was closed. Prose, not
a changelog. Group related PRs under one heading.>

### Also in this batch

- **<Short label>** (#n): one or two lines each for the smaller items.

## Operator note          ← only if a human must DO something
## Migration note         ← only if migrations changed
## Deploy note            ← always

<!-- AGENT-REVIEW:START -->
...six checklist items, every box [x]...
<!-- AGENT-REVIEW:END -->

🤖 Generated with [Claude Code](https://claude.com/claude-code)
```

Without semver machinery (Step 1b): the heading drops `(vOLD → vNEW)`, the
opening line drops the tagging and deploy claims it cannot back, and the
`release:<bump>` paragraph becomes one line: "No `release:*` label: this repo has
no semver tag workflow, so merging creates no tag."

Headings describe **the problem solved**, not the PR. Past releases use
"The empty string was a config hole", "The restore path did not work",
"Production health check pointed at a path that never existed".

### The three notes

- **Operator note**: anything a human must do around the deploy. Think of renamed env
  vars (with an old→new table), a new variable to set, a feature that ships
  *off* and needs turning on. Include the restart caveat where it applies: with
  a `depends_on` health gate, a plain `docker compose restart` can leave a
  service untouched, so a new env value never reaches the process. Use the
  project's own stop/start scripts instead.
- **Migration note**: one bullet per migration. Each says what it does, whether it is
  additive or destructive, and whether it is idempotent. Call out any drop
  explicitly and say why it is safe (e.g. expand/contract split across two
  revisions so no intermediate commit is inconsistent).
- **Deploy note**: always. State the tag (when there is one) and which deploy
  workflow the merge triggers, e.g. `deploy-staging`, or that it triggers none. If a lockfile changed, say **"this is a rebuild, not a
  plain restart."**

### AGENT-REVIEW section

Mandatory whenever RELEASE MACHINERY lists an AGENT-REVIEW template, whatever
labels the PR carries; leave it out when it lists none. Do not reason from the
`agent-authored` label: a release PR opened with `gh pr create` may carry none,
and the section is enforced anyway. The local `hook-check-agent-review.sh`,
where the repo registers it, blocks every `gh pr create|edit` whose body lacks
the section or has a box unticked, and a server-side checklist check, where the
repo has one, fails on the same body. Copy the six items from
`.github/PULL_REQUEST_TEMPLATE.md` and tick each with a **specific
justification for this batch**, not a bare `[x]`:

```
- [x] No destructive ops added without a second barrier: `20260812002` drops
      `<table>.<old_column>`, deliberately split into its own revision so it
      runs only after the data moved to `<other_table>.<new_column>`
```

If an item genuinely does not apply, say why it does not apply. Never tick a
box you have not checked.

## Step 4: Create the PR

`--base` is the release branch from the `=== REPO ===` line (`master` in the
example). With semver machinery, apply the label **at creation**, so
`semver-check` sees exactly one:

```bash
gh pr create --repo OWNER/NAME --base master --head develop \
  --label "release:minor" \
  --title "release: v1.9.0: <headline item> (#123), <second item> (#124), <third item> (#125)" \
  --body-file /tmp/<project>-pr-body-release-190.md
```

Title format: `release: vX.Y.Z: <2-3 headline items with issue numbers>`. No
em-dash, in the title or the body: the global style rule forbids it.

Without semver machinery, drop `--label` and the version:

```bash
gh pr create --repo OWNER/NAME --base main --head develop \
  --title "release: <headline item> (#123), <second item> (#124)" \
  --body-file /tmp/<project>-pr-body-release-<date>.md
```

## Step 5: Verify the gates

```bash
gh pr view <PR> --repo OWNER/NAME --json labels,statusCheckRollup \
  -q '{labels: [.labels[].name], checks: [.statusCheckRollup[] | {name, status, conclusion}]}'
```

Expect the repo's own checks to pass. Which checks that are differs per repo:
take the ones the merge waits for from the `required on <release-branch>:` line
of REQUIRED CHECKS, not from a fixed list. With semver machinery that usually
includes `Validate release label`; a repo may or may not run a server-side
checklist check such as `agent-pr-checklist` (one that relies on the local hook
alone reports none). Jobs that skip on release PRs, such as an auto-merge job,
report as skipped; that is normal, not a failure.

The check list can differ from that expectation in three ways. Tell them apart
before reporting the gates green:

- **A check is absent and not required.** A workflow with a trigger-level
  `paths` filter (frontend tests, type-check, backend tests) does not start when
  the batch touches no matching file. Absent with no matching changes is normal;
  absent with matching changes is a CI problem to investigate.
- **A check is absent and required.** Compare the absent checks with the
  `required on <release-branch>:` line of REQUIRED CHECKS. A workflow its `paths`
  filter keeps from starting never reports, so a required check sits on
  "Expected: Waiting for status to be reported" forever and **the PR cannot
  merge**. Say so in the report, with the fix from Troubleshooting. A job
  skipped by its own `if:` is different: it reports as skipped, which passes a
  required check. On `required on <release-branch>: unknown`, read the rules
  yourself: `gh api repos/OWNER/NAME/rules/branches/<release-branch>` (rulesets)
  and `gh api repos/OWNER/NAME/branches/<release-branch>` (classic protection),
  look for `required_status_checks`.
- **A run the PR did not cause is listed.** The release PR's head *is*
  `develop`, so GitHub shows every run on the head SHA, including a
  push-triggered one such as the deploy of the merge that preceded the PR. It
  needs no action. Confirm with
  `gh run list --workflow <file> --json event,headSha`: `event: push` on the
  PR's head SHA.

To wait for them without polling by hand:

```bash
prev=""
while true; do
  s=$(gh pr checks <PR> --repo OWNER/NAME --json name,bucket 2>/dev/null) || { sleep 30; continue; }
  [ -z "$s" ] && { sleep 30; continue; }
  cur=$(jq -r '.[] | select(.bucket!="pending") | "\(.name): \(.bucket)"' <<<"$s" | sort -u)
  comm -13 <(echo "$prev") <(echo "$cur")
  prev=$cur
  jq -e 'all(.bucket!="pending")' <<<"$s" >/dev/null 2>&1 && { echo "ALL CHECKS COMPLETE"; break; }
  sleep 30
done
```

## Step 6: Stop

**Do not merge.** No server-side protection on the free tier makes merging to
the release branch the user's call. Report the PR URL, the bump and its
reasoning (or that the repo has no semver machinery), the green checks, and any
operator action needed before the deploy.

With semver machinery, the tag appears automatically after the user merges:

```bash
git fetch origin --tags --quiet && git tag --sort=-v:refname | head -3
git show v1.9.0 --no-patch --format='%s'
```

The tag is annotated, tagged by `github-actions[bot]`, with message
`Release vX.Y.Z (PR #N: <title>)`.

## Gotchas

- **The label must be present at merge, not just at creation.** `semver-tag.yml`
  re-reads the labels of the merged PR. Removing it after CI goes green fails
  the tag job with "Expected exactly one release:* label".
- **Exactly one `release:*` label.** Two labels fail `semver-check`; the tag job
  fails the same way as a defence in depth.
- **`--label` at creation beats `gh pr edit` after.** `semver-check` runs on
  `opened`, so creating unlabelled fires one red check before the label lands.
- **An unlabelled PR to the release branch fails the tag job after the merge has landed.**
  PR #2205 (ad-hoc hotfix, pre-convention) merged fine, then `Semver Tag` ran
  and **failed**: `Expected exactly one release:* label, found 0`. The commit
  is on master, untagged, and the failure is only visible in the Actions tab.
  The `skip` branch covers only a *direct push* with no PR behind it, never an
  unlabelled PR. Label before merging, always.
- **Merge commits on the release branch are not "the release branch is ahead".**
  Every past release leaves one. Only non-merge commits there are a problem.
- **`latest tag: none (v0.0.0 assumed)`** means the repo has no version tags yet.
  With semver machinery the first release tags from v0.0.0; without it, ignore
  the version lines.
- **The tag is computed from the latest existing tag**, not from the PR title.
  A title saying v1.9.0 while the label says `patch` produces v1.8.1 and a
  title that lies. Recompute the title from the label.
- **`git tag` by hand breaks the next release.** The workflow reads the highest
  existing tag; a stray tag shifts every future version.

## Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| `Validate release label` fails: "no release label" | created without `--label` | `gh pr edit <PR> --add-label release:minor` |
| The checklist check fails (repos with a server-side checklist check) | AGENT-REVIEW section missing, or a box left `[ ]` | restore from `.github/PULL_REQUEST_TEMPLATE.md`, tick every box with a justification, `gh pr edit <PR> --body-file <file>` |
| `hook-check-agent-review.sh` blocks `gh pr create` or `gh pr edit` | AGENT-REVIEW section missing from the `--body-file`, a box left `[ ]`, or the body passed inline | restore from `.github/PULL_REQUEST_TEMPLATE.md` into the body file, tick every box with a justification, rerun with `--body-file` |
| `dependency-audit` fails | a time-boxed exception expired | check `docs/governance/audit-exceptions.yml`; take the fix if past cooldown, otherwise re-date to the cooldown end; never override the cooldown for a security label |
| No tag after merge | label removed before merge, or direct push | check the `Semver Tag` run; re-tagging by hand needs care since it becomes the base for the next release |
| `collect.sh` shows a non-merge commit on the release branch | hotfix landed directly on it | back-merge the release branch into develop before releasing |
| `collect.sh` exits 1: `origin/<x> does not exist` | wrong `--base`/`--head`, or the default branch is not the release branch | pick the right name from the listed remote branches and pass `--base` |
| `collect.sh` exits 1: `cannot pick a release branch` | default branch is develop and there is no master/main | pass `--base <release-branch>` |
| Required check stuck on "Expected: Waiting for status to be reported" | its workflow has a trigger-level `paths` filter the batch does not match, so it never starts and never reports | durable, in the repo: drop `paths` from the `pull_request` trigger, add a light job that lists the PR's files (`gh api --paginate repos/OWNER/NAME/pulls/N/files`) and decides relevance, and gate the heavy jobs with a job-level `if:`, failing open when the listing fails. Test it with a throwaway draft PR whose base is the feature branch itself, so the diff holds only the probe change; a workflow whose `pull_request` trigger has a `branches:` filter that excludes the feature branch does not start on that draft, so widen the filter in the probe change or test against the real base. One-off: a ruleset bypass, which needs a bypass actor on the ruleset first (with none, even an admin gets no "merge without waiting") |
| Check list shows a deploy run on the release PR | a push-triggered workflow ran on `develop`'s head SHA, which is the PR's head | none: the PR did not cause it; `gh run list --workflow <file> --json event,headSha` shows `event: push` |
