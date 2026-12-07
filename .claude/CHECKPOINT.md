State as of 2026-12-07. Change in progress: issue #366 (adopt engineering-standards v1.6.0) on branch chore/adopt-engineering-standards-v1-6-0, cut from dev at b5d6285, draft PR into dev.

What this change did: added `.agents/agent-standard.md`, a byte-for-byte copy of `docs/agent-standard.md` from engineering-standards v1.6.0 (checked with `cmp`). The repo had no `.agents/` folder before, so this is the first copy, not a recopy. The new "User interface" section of the standard applies here only to backend templates and emails; TerraCore has no UI library yet, so the existing ones stay as they are.

Pending:
- The rest of the agent standard adoption from earlier releases is not done: there is no `AGENTS.md` (the repo has its own Spanish `agents.md`, which would clash with `AGENTS.md` on case-insensitive filesystems) and `CLAUDE.md` does not import `@AGENTS.md`. Nothing reads `.agents/agent-standard.md` yet until that adoption lands. It needs an owner decision on what to do with `agents.md`.
- The workflow refs upgrade to v1.6.0 goes in PR #365.
- From the previous checkpoint (2026-10-04), still open per docs/ROADMAP.md: Meta setup for WhatsApp by the owner, differing Excel header formats between front and back, and size/row caps duplicated by hand. The daily dev -> stg promotion is promote-dev-to-stg.yml; stg -> main is merged by the owner by hand.
