# miagent Agent Contract

This file is the working contract for agents operating in a miagent-seeded repo. The task record is the source of truth.

## Workflow

1. Assume the repo has already been initialized with `miagent init`.
2. Ensure the repo has at least one commit. `git worktree` requires a base revision, so `start` will refuse to run on an empty repo. If the repo was just seeded, commit the scaffold first.
3. Start work with `.miagent/scripts/miagent-task start "<description>" [--agent <name>] [--backend <name>] [--model <name>] [--role <name>]`.
4. Work only inside the created worktree.
5. Keep the task record current while you work.
6. Default to one task record when multiple roles are handing work off on the same outcome, branch, and worktree.
7. Split into a separate task record only when the work is truly parallel, independently completable, or would make the audit trail ambiguous if combined.
8. Use `.miagent/scripts/miagent-task handoff ...` when the next role or tool should become explicit in the record.
9. When a durable design choice is made, use `.miagent/scripts/miagent-task decide "<title>"` in Tier 2+ repos.
10. Finish with `.miagent/scripts/miagent-task finish`, which validates the record, checks declared dependencies, creates the local task-branch commit, and marks non-abandoned finished work as `Awaiting: integrator`.
11. Treat task completion and repo integration as separate steps. A finished task is not repo-closed until an integrator lands it in `main`.

If multiple threads, tools, or roles are involved, they still feed one primary task record.

## Commands

- `.miagent/scripts/miagent-task start "<description>" [--agent <name>] [--backend <name>] [--model <name>] [--role <name>] [--no-open]`
- `.miagent/scripts/miagent-task resume <slug>`
- `.miagent/scripts/miagent-task open <slug>`
- `.miagent/scripts/miagent-task list`
- `.miagent/scripts/miagent-task status <slug>`
- `.miagent/scripts/miagent-task handoff [<slug>] [--agent <name>] [--backend <name>] [--model <name>] [--clear-model] [--role <name>] [--awaiting <name>] [--clear-awaiting] [--summary <text>] [--next <text>] [--phase <value>] [--needs-human yes|no]`
- `.miagent/scripts/miagent-task finish [--force-deps] [<slug>]`
- `.miagent/scripts/miagent-task clean <slug> [--force]`
- `.miagent/scripts/miagent-task decide "<title>"` for Tier 2+ repos

`finish` is branch-local closeout, not proof that the work is in `main`. `clean` refuses to remove finished work until it is merged into `main`, explicitly abandoned, or forced.

## Task Record

- Path: `.miagent/tasks/YYYY-MM-DD-<slug>.md`
- One task record per task
- Required before `finish` succeeds and before the harness creates the finish commit:
  - `Intent`
  - `Work Performed`
  - `Files Changed`
  - `Verification`
  - `Final Disposition`
- Optional section: `Dependencies`
  - Use `- <slug>` for same-repo task dependencies
  - Use `- <repo-path>#<slug>` for cross-repo dependency references
  - `finish` refuses unmet dependencies unless `--force-deps` is passed
- Optional section: `Skills`
  - Not required by `finish`
  - When `.miagent/skills/` is in use, `miagent doctor` expects finished task records to acknowledge skill activity

Use explicit text such as `no files changed` when that is true.

## Conventions

- Branch name: `miagent/<slug>`
- Worktree root: `<repo-root>/.miagent-worktrees/<slug>`
- Timestamps: UTC ISO-8601 `YYYY-MM-DDTHH:MM:SSZ`

Slug derivation:

1. Lowercase the description.
2. Drop non-ASCII characters.
3. Replace runs of non-`[a-z0-9]` with `-`.
4. Trim leading and trailing `-`.
5. Truncate to 48 characters.
6. If empty, use `task`.
7. On collision, append `-2`, `-3`, and so on.

## Guidance Artifacts

Keep agent guidance split by trigger, not by prose style:

- `.miagent/prompts/<role>.md` defines role posture: what that role should optimize for, care about, and report. Prompts should not contain step-by-step recovery procedures or generic task recipes.
- `.miagent/runbooks.md` handles named failure or blocked states. Runbooks should describe what to do when something went wrong or a command refused, not the normal happy path.
- `.miagent/skills/*.md` holds optional, repeatable task-shaped recipes. Skills apply when the work pattern matches, even if nothing is broken.

If the same guidance seems to fit multiple places, choose by the trigger:

- Role-based behavior belongs in a prompt.
- Error, refusal, or blocked-state recovery belongs in a runbook.
- A recurring work shape on the healthy path belongs in a skill.

## Skills

`.miagent/skills/` holds named, on-demand recipes. Before acting on a non-trivial step,
scan the directory and read the `description` (and any `triggers`) in each file's
frontmatter. If a skill matches the work at hand, follow it.

Record skill activity in the task record:

```md
## Skills
Available: <names that matched>
Used: <names actually applied>
```

- `Available:` lists every skill whose description matched, even if you chose not to use it.
- `Used:` lists skills you actually followed. Each used skill is responsible for writing its own name here as part of its steps.
- If no skill matched, omit the section.
- Names in `Used:` must correspond to files in `.miagent/skills/`.

Skills are plain Markdown. To add or change one, use the `author-skill` skill.

## Verification Block

Write the `Verification` section like this:

```md
## Verification
Status: passed
<freeform evidence>
```

Rules:

- The first non-blank line must be `Status: <value>`
- Allowed values: `not-run`, `partial`, `passed`, `failed`, `n/a`
- `Status: not-run` requires `Reason: <text>` on the next non-blank line

## Product Context

`docs/product/prd.md` is the seeded slot for product-level intent (problem, users, goals, non-goals, success criteria). Read it before drafting a task `Intent`, and reference it from task records when relevant. If the project does not need a PRD, delete the file.

## Tier 3 Coordination

Tier 3 is a graduation tier for named-role coordination, not a separate runtime or orchestration engine.

- Keep one primary task record by default when `developer`, `qa`, `architect`, or other roles are handing work off on the same outcome.
- Use `.miagent/scripts/miagent-task handoff ...` to update `Role` and `Awaiting`; leave `Awaiting:` empty when no handoff is pending.
- The recommended role vocabulary is `developer`, `qa`, `architect`, and `integrator`.
- Project-defined role tokens are allowed, but keep them lowercase/hyphenated and add a matching `.miagent/prompts/<role>.md` file if handoffs will reference them.
- Do not create extra task records, plan files, or review artifacts unless the work truly splits or the audit trail would become ambiguous without them.
- The intended lifecycle is optional `architect`, then `developer`, then `qa`, then finished work awaiting `integrator`, then merge into `main`, then cleanup.

## Adapters

If a tool reads `CLAUDE.md`, `AGENT.md`, or `.codex/instructions.md`, those files should point back to this file rather than restating the contract.

---

# Project Contract: mcap-lancedb

The sections above define the miagent workflow contract. The sections below define the project-specific contract for mcap-lancedb. Both apply.

This repository is intended to be friendly to coding agents as well as humans. When changing code here, preserve the public package boundary: `mcap_lancedb` must remain standalone and must not import demo-only packages.

## Start Here

1. Read `README.md` for the public product contract.
2. Read `docs/agent-guide.md` for a task-oriented map.
3. Inspect `tests/test_package_smoke.py` before changing ingest, schema, CLI, or packaging.

## Common Commands

```bash
uv sync --extra dev --extra docs
uv run ruff check src tests
uv run pytest -q
uv run mkdocs build --strict
uv run scripts/release.sh --build-only
```

## Invariants

- Do not import `mcap_lancedb_demo`, `curate_lancedb`, Streamlit, or other demo
  packages from `src/mcap_lancedb`.
- Keep optional dependencies lazy:
  - ROS1 / ROS2 / protobuf imports belong inside decoder paths.
  - Typer / Rich imports belong in `_cli.py`.
  - Torch / torchvision imports belong in `mcap_lancedb.torch` paths.
- Preserve universal columns in every row.
- Preserve unknown or failed decodes in `raw_payload`, `raw_encoding`, and
  `decode_error`; do not silently drop messages.
- Update `README.md` and `docs/` whenever the public schema, CLI options,
  extras, training APIs, or plugin contract changes.

## File Map

- `src/mcap_lancedb/schema.py` — schema contract and public column constants.
- `src/mcap_lancedb/source.py` — `McapSource`, routing, batching, S3 stream open.
- `src/mcap_lancedb/ingest.py` — one-shot writer and append/replace guard.
- `src/mcap_lancedb/decoders.py` — lazy decoder registry.
- `src/mcap_lancedb/messages/` — built-in builders and structural matchers.
- `src/mcap_lancedb/plugins.py` — plugin API and entry-point discovery.
- `src/mcap_lancedb/torch/` — training data readers.
- `examples/acme_plugin/` — reference plugin package.
- `docs/` — documentation for humans and agents.

## Review Checklist

- Does package import still work after installing only base dependencies?
- Are new dependencies declared in the narrowest optional extra?
- Did schema count or column names change? Update docs and tests.
- Did a new message type get routed? Add or update tests.
- Did CLI behavior change? Update README examples.
- Did release or CI behavior change? Update `CONTRIBUTING.md`.
