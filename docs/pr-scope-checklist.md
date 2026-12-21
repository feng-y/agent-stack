# Pull request scope checklist

Every pull request must be based on `origin/main`, not on an installed release checkout.

## Before creating a PR

```sh
git fetch origin main
git status --short
git switch -c <branch> origin/main
# make the change, then:
git diff --check origin/main...HEAD
git diff --stat origin/main...HEAD
```

The worktree must be clean except for the intended change. Do not use a branch that contains a deployment-only commit, local release packaging, or an installed-prefix change as the PR head. If work started from such a checkout, create a clean worktree from `origin/main` and cherry-pick only the intended commits.

## Review gate

The PR description must list:

- the exact base and head SHA;
- the complete changed-file list;
- focused verification commands and results;
- any release/deployment commits deliberately excluded from the PR.

A reviewer must reject the PR when its diff contains unrelated release, packaging, or environment changes. A green local test is not evidence that the PR scope is correct.
