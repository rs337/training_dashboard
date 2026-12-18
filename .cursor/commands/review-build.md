Review the latest commit(s) that implement the plan named after this command (in `docs/plans/`).

Check, in this order:
1. Data isolation: every new query and route is scoped to the session's user; `tests/test_isolation.py` covers them.
2. Does it do what the plan says? List anything missing or different.
3. Bugs and edge cases (empty weeks, race weeks, already-planned days, bad form input).
4. Missing tests.

Run `uv run pytest`. Report findings with the most serious first, then ask before fixing anything.
