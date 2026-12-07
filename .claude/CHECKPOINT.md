State as of 2026-12-07. Change in progress: issue #380 (adopt engineering-standards, pending sections v1.4.0, v1.6.0, v1.7.0, v1.9.0) on branch chore/adopt-engineering-standards, cut from dev at f8fbce4, draft PR into dev.

What this change did:
- `.agents/agent-standard.md` recopied from `docs/agent-standard.md` of the engineering-standards checkout (v1.11.1), byte-for-byte (checked with `diff`). Covers the recopy step of v1.4.0, v1.6.0 and v1.9.0.
- `CONTRIBUTING.md` created from `templates/docs/CONTRIBUTING.md`, with the "Branches and commits" section unchanged and the rest filled for this repo (v1.7.0). TOC written by hand to match the headings; `docs_toc.py --fix` was not run.
- `renovate.json` added: preset pinned to `v1.11.1`, `pip-compile` manager over `backend/requirements/{base,dev}.txt`, and the caps `dependabot.yml` enforced (Django <6.1, redis <9, no major/minor of the `python` image) as `packageRules` (v1.9.0 step 1).
- `CLAUDE.md` documents Renovate and the two new root files.

Pending:
- `.github/dependabot.yml` is not deleted: the agent run could not delete files. The v1.11.x upgrade PR from `propagate-release.yml` deletes it; until then Dependabot and Renovate may open the same updates.
- v1.9.0 step 2: `docs_check.py --enforce` was not run (outside the commands allowed to the agent) and this repo has no `shared-docs-check.yml` caller, so there is no `enforce: true` to set. Adding that caller is a separate task.
- `make -C backend test`, `make -C backend check` and `makemigrations --check` could not run in the agent environment (no `SECRET_KEY`); the change touches no Python.
- Still open from the previous checkpoint: no `AGENTS.md` (the Spanish `agents.md` would clash on case-insensitive filesystems) and `CLAUDE.md` does not import `@AGENTS.md`, which needs an owner decision. Also per docs/ROADMAP.md: Meta setup for WhatsApp by the owner, differing Excel header formats between front and back, and size/row caps duplicated by hand.
