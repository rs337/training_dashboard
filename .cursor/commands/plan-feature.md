Plan the feature described after this command (or the next item in AGENTS.md if none is given). Don't write code.

1. Read AGENTS.md and the code the feature touches. Reuse existing routes, tables and patterns where they fit.
2. Ask me about anything unclear before writing the plan: behaviour I'd notice, edge cases (already-planned days,
   race weeks, empty weeks), and anything that changes the schema. Group the questions; offer options.
3. Then write the plan, covering:
   - what I'll be able to do, in a few plain sentences
   - schema changes (a versioned migration that backs the DB up first, `user_id` on any new table)
   - routes, templates and where the UI goes (desktop and phone layout)
   - the tests to write, including `tests/test_isolation.py` cases for every new route and table
   - a short manual check I can do in the browser
   - what is deliberately left out
4. Save it to `docs/plans/<feature-name>.md` and commit it as "Plan: <feature name>". Don't push.
