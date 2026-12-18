Implement the plan file named after this command (in `docs/plans/`). Follow AGENTS.md.

- Write the tests from the plan first, then the code. Add `tests/test_isolation.py` cases for every new route and table.
- Never touch `data/dashboard.db` while experimenting. To try a migration or the UI, copy it first:
  `cp data/dashboard.db /tmp/dash-copy.db` and run with `DASHBOARD_DB=/tmp/dash-copy.db` on port 8001.
- Run `uv run pytest` and keep going until everything passes.
- If the plan is unclear or turns out to be wrong, stop and ask me instead of guessing.
- When tests pass, commit (don't push), then tell me in a few lines what changed and exactly how to try it
  in the browser on the copy.
