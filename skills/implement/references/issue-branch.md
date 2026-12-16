# Issue branch: resolve the worktree, then put it on `issue-<N>-<slug>`

One procedure, used by three skills (#422, D4; #258, D2):

- `/implement`: Phase 1 step 1 (resolve) and Phase 2 step 1 (branch);
- `/refine`: at the end of Phase 4, so the retro that follows has a branch to
  commit on, and `/implement` later continues on it;
- `/decompose`: Step 3, for the tracking branch its draft PR is opened from.

Whichever skill runs it second finds the first one's branch and reuses it; it
never fails on it and never creates a second one.

`<N>` is the issue number. `<slug>` is the short kebab-case summary of the
issue title that the branch carries (`issue-<N>-<slug>`), which is why the
issue is fetched first. The result is `<worktree>`, one absolute path, and the
branch checked out there.

## Step 1: Resolve the worktree

```bash
~/.claude/bin/git-resolve-worktree.sh --issue <N> --create <slug> <hint-if-given>
```

The hint is only `/implement`'s: the second word of its arguments, if the user
gave one. It may be the exact name of a worktree (an exact name always wins
over a longer sibling, so `<repo>` means the main tree, not `<repo>-dev1`), any
unique substring of its path, or an absolute path. `/refine` passes none.

`--issue` is tried when no hint resolves it: it finds the worktree already on
branch `issue-<N>-*`, which is how resumed work is picked up without anyone
typing a path. On new work that branch does not exist yet, or exists without a
tree on it: that is normal, and the script then simply reports the current
worktree, exactly as it does with no arguments at all. Single-worktree projects
therefore never notice the worktree concept.

`--create` matters in one repository only: the toolkit checkout that
`~/.claude/bin` points into, whose branch is live in every session. When the
answer would be that tree, the script answers with the sibling worktree
`../<repo>-<N>` instead, creating it on `issue-<N>-<slug>` from `origin/<base>`
or reusing it when it exists. Everywhere else `--create` changes nothing.

The script prints one absolute path and exits 0, or prints nothing to stdout and
exits non-zero. Non-zero means the user's own hint was wrong or ambiguous, two
trees are on `issue-<N>-*`, or `--create` could not make the sibling; its
stderr says which. **Then stop and show the user its stderr**: it lists the
candidates with their branches. Do not pick one yourself and do not fall back
to the current directory; an unresolved hint is a question for the user, not a
guess to make. (An unattended run reports it as its failure.)

## Step 2: Put it on the issue branch

```bash
git -C <worktree> branch --show-current
```

1. **Already on `issue-<N>-*`** (resolved via `--issue`, created by `--create`,
   or switched by an earlier run of this procedure): done. Keep that branch,
   also when its slug differs from the one you would pick now.
2. **Otherwise, look for an existing local branch:**
   `git -C <worktree> branch --list 'issue-<N>-*'`.
   - Exactly one: `git -C <worktree> switch <that-branch>`.
   - Several: stop and ask the user which one, listing them. (Unattended: report
     it as the failure.)
   - None: `git -C <worktree> switch -c issue-<N>-<slug>`.

**Uncommitted changes**, when step 2 would switch:

- `/refine` (D7): if `git -C <worktree> status --porcelain` prints anything,
  do not switch or create. Report `Issue branch: not created, <worktree> has
  uncommitted changes`. Unrelated work must never move onto an issue branch;
  the retro then takes the PR route.
- `/decompose` (#258, D3): the same check, but it stops there: a tracking
  branch carries only the decomposition, and without a branch there is no
  draft PR. Tell the user which tree is dirty.
- `/implement`: switches as it always has; the changes move along.

## Report

State the result before anything is committed:

```
Working in: <worktree>  [issue-<N>-<slug>]
```
