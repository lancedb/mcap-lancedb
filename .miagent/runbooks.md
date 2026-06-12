# Runbooks

Runbooks are for named failure or blocked states only. If the guidance applies
to the normal path, it belongs in `AGENTS.md` or a skill instead.

## Start Fails Before First Commit

`git worktree` needs a committed base revision. If `.miagent/scripts/miagent-task start` reports that the repo has no initial commit:

1. Review the seeded files.
2. Make the baseline commit for the initialized repo.
3. Retry `.miagent/scripts/miagent-task start`.

## Finish Refuses To Complete

Check the task record for the required sections:

- `Intent`
- `Work Performed`
- `Files Changed`
- `Verification`
- `Final Disposition`

The `Verification` section must start with `Status: <value>`. If the value is `not-run`, the next non-blank line must be `Reason: <text>`.

## Clean Refuses Finished Work

If `.miagent/scripts/miagent-task clean <slug>` refuses to remove a finished task:

1. Check whether the task branch has actually been merged into `main`.
2. If the work is intentionally being dropped, make that explicit in `## Final Disposition` with `abandoned`.
3. Rerun `clean` after the branch is merged or the abandonment is recorded.
4. Use `--force` only when you intentionally want to override the integration-debt guard.
