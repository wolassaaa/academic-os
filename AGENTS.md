# Academic OS — notes for coding agents

The checks are the spec. Before you finish, all of these must pass (CI runs the same):

    python -m pytest -q                      # includes tests/test_repo_rules.py
    python -m ruff check src tests scripts
    python scripts/check-publishable.py
    node tests/<name>.test.cjs .             # when you touch src/academic_os/web/board/*.js

What the checks cannot tell you:

- Owner decisions win. Sync and import code never overwrite what the owner set (status, schedule, completion, mail review).
- External writes (Google/Feishu calendars, notifications) are idempotent: a retry never creates a second event or message.
- Mail never becomes a to-do without the owner's confirmation. No model/LLM calls; analysis is disabled by design.
- "Completed" is the owner's own workflow, not a submission to the school.
- Real accounts, the Windows service and a second PC cannot be proven by offline tests; report them as not verified.
- Tests, screenshots and commits use synthetic or demo data only.
- Stay small: SQLite, no frontend build step, no new frameworks or services. Write the failing regression test first.
