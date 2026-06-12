---
name: author-skill
description: Use when the user proposes adding a new entry under .miagent/skills/ or says "let's build a skill that..."
triggers:
  - "let's build a skill"
  - "build a skill that"
  - "create a skill"
  - "author a skill"
  - "new skill for"
applies-to: any
status: stable
---

# Author Skill

## When to Use
The developer wants to add a new entry under `.miagent/skills/` - either for the local
project or as a candidate for promotion into the miagent seed.

## Steps

1. **Check for duplicates.** Read `AGENTS.md`, every file under `.miagent/prompts/`,
   `.miagent/runbooks.md`, and every existing file under `.miagent/skills/`. If the
   proposed concern is already covered, recommend extending that material instead of
   creating a new skill and stop.

2. **Force a crisp `description`.** Insist on a single sentence that names a concrete
   situation, not a topic. Reject "things about testing"; accept "when verification
   fails because the test suite was skipped." This sentence is the agent's pattern-match
   target - vague descriptions are how skill systems rot.

3. **Bound the scope.** One skill is one recipe. If the proposed steps fan out into
   multiple unrelated concerns, propose splitting before drafting.

4. **Draft the skill file at `.miagent/skills/<name>.md`.** Apply the frontmatter shape
   (`name`, `description`, optional `triggers`, `applies-to`, `status`). Required
   sections: `When to Use`, `Steps`, `Self-Tests`. Optional: `Cross-Platform Notes`.

5. **Write 1-3 self-tests inline.** Each scenario has `Setup`, `Run`, `Expected`.
   A skill with no self-tests is not done.

6. **Verify on both backends.** Open the worktree in Zed.
   - Run the trigger phrase under Claude Code. Confirm the skill fires and each
     scenario's Expected outcome holds.
   - Switch backend to Codex. Confirm the same.
   - Record both outcomes in the task record's `## Verification` block.

7. **Update the task record's `## Skills` block.** Append `author-skill` to `Used:`
   (creating the section if absent).

8. **Decide scope.**
   - **Project-local:** commit `.miagent/skills/<name>.md` in this repo.
   - **Core promotion:** open a PR against the miagent repo at
     `seed/common/.miagent/skills/<name>.md`. The bar for core is high - the skill
     must apply across project types and must not duplicate `AGENTS.md` or any role
     prompt.

## Self-Tests

### Scenario 1: New project-local skill
- Setup: a downstream repo with no existing skill or runbook matching "turn the task
  record into a commit body."
- Run: developer says "let's build a skill that turns the task record into a commit
  message."
- Expected: the agent walks through steps 1-7, producing
  `.miagent/skills/task-to-commit.md` with valid frontmatter, at least one self-test,
  and updates the originating task record's `## Skills` block with
  `Used: author-skill`.

### Scenario 2: Reject duplicate
- Setup: `.miagent/runbooks.md` already contains the "Finish Refuses To Complete"
  recipe.
- Run: developer says "let's build a skill for what to do when finish refuses."
- Expected: the agent identifies the duplicate in `runbooks.md` and recommends
  extending the runbook instead of creating a new skill. No new file is written.

### Scenario 3: Reject vague description
- Setup: any repo.
- Run: developer proposes a skill described as "stuff about tests."
- Expected: the agent refuses to draft until the developer provides a concrete trigger
  sentence.

## Cross-Platform Notes

Both Claude Code and Codex (via the `AGENTS.md` adapter chain) read this skill the
same way. Claude Code does not invoke it through its native `Skill` tool; invocation
is by `AGENTS.md` convention. Don't add backend-specific behavior.
