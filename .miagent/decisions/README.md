# Decisions

Tier 2 decision records capture durable choices that outlive a single task.

- New files are named `YYYYMMDDTHHMMSSZ-<slug>.md` (UTC timestamp + slug)
- Legacy files use `NNNN-<slug>.md`; both forms coexist and sort correctly
- The prefix is allocated at `decide` time so concurrent branches never collide
- Each record links back to exactly one primary task record
